"""Render a self-contained Korean comparison from two AskDB quality runs.

    python scripts/quality_report.py BEFORE.json AFTER.json OUTPUT.html
"""
import argparse
import base64
import hashlib
from html import escape
import json
import math
from pathlib import Path


def esc(value):
    return escape(str(value), quote=True)


def number(value, *, delta=False):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    result = f"{value:,.2f}".rstrip("0").rstrip(".")
    return ("+" if delta and value > 0 else "") + result


def change(old, new, *, time=False):
    if old is None or new is None:
        return "—"
    diff = round(new - old, 2)
    tone = "" if not diff else "good" if (diff < 0) == time else "bad"
    return f'<b class="{tone}">{number(diff, delta=True)}</b>'


def indexed(report):
    result = {}
    for area in report["areas"]:
        name = area["name"]
        if name in result or not 0 <= area["score"] <= 100:
            raise ValueError(f"영역 이름이 중복되거나 점수가 범위를 벗어났습니다. {name}")
        result[name] = area
    return result


def score_row(name, old, new):
    before, after = old.get("score"), new.get("score")
    improved = before is not None and after is not None and after > before
    tags = ["all"]
    if after is None or after <= 90:
        tags.append("low")
    if improved:
        tags.append("up")
    if new.get("skipped") or new.get("failed") or new.get("issues"):
        tags.append("issues")

    def details(label, row):
        if not row:
            return f"<p>{label} 측정값 없음</p>"
        notes = "".join(f"<li>{esc(issue)}</li>" for issue in row.get("issues", []))
        counts = " · ".join(f"{title} {number(row.get(key))}" for key, title in
                            [("modules", "모듈"), ("passed", "통과"), ("failed", "실패"), ("skipped", "건너뜀")])
        return f"<p><b>{label}</b>　{counts}</p>" + (f"<ul>{notes}</ul>" if notes else "")

    tone = "bad" if after is None or after <= 90 else "good"
    meter = "" if after is None else (
        f'<span class="track" aria-hidden="true"><i style="width:{float(after)}%"></i></span>')
    label = "미측정" if after is None else "미달" if after <= 90 else "달성"
    counts = "".join(f'<td data-label="{label}">{number(new.get(key))}</td>' for key, label in
                     [("modules", "모듈"), ("passed", "통과"), ("failed", "실패"), ("skipped", "건너뜀")])
    return f'''<tr data-tags="{' '.join(tags)}">
      <th scope="row"><details><summary>{esc(name)}</summary>
      {details('개선 전', old)}{details('개선 후', new)}</details></th>
      <td data-label="개선 전">{number(before)}</td><td data-label="개선 후" class="{tone}"><strong>{number(after)}</strong>{meter}</td>
      <td data-label="차이">{change(before, after)}</td>{counts}<td class="{tone}"><span class="pill">{label}</span></td></tr>'''


def timing_table(old, new, *, chat):
    """Targets belong to the after run. Unavailable measurements stay blank."""
    if chat:
        labels = {"feedback": "전송 후 첫 반응", "first": "첫 답변 표시", "final": "답변 완료",
                  "first_overhead": "첫 표시까지 추가 시간", "final_overhead": "완료까지 추가 시간",
                  "server": "서버 처리"}
        key, limits = "results_ms", "limits_ms"
        columns = ("전 p50", "후 p50", "전 p95", "후 p95", "p95 차이", "p95 목표")
    else:
        labels = {"initial": "최초 동기화", "unchanged": "변경 없음", "selected": "선택 동기화", "uploads": "파일 업로드"}
        key, limits = "median_ms", "targets_ms"
        columns = ("개선 전", "개선 후", "차이", "목표")
    before, after = old.get(key, {}), new.get(key, {})
    rows = []
    for item, title in labels.items():
        if item not in before and item not in after:
            continue
        left, right = before.get(item), after.get(item)
        cells = []
        if chat:
            left, right = left or {}, right or {}
            cells.extend([number(left.get("p50")), number(right.get("p50"))])
            left, right = left.get("p95"), right.get("p95")
        limit = new.get(limits, {}).get(item)
        tone = "" if right is None or limit is None else "good" if right <= limit else "bad"
        cells.extend([number(left), f'<strong class="{tone}">{number(right)}</strong>',
                      change(left, right, time=True), number(limit)])
        values = "".join(f'<td data-label="{key_label}">{v}</td>' for key_label, v in zip(columns, cells))
        rows.append(f'<tr><th scope="row">{title}</th>{values}</tr>')
    if not rows:
        return "<p>측정값 없음</p>"
    headings = "".join(f'<th scope="col">{col}</th>' for col in columns)
    return f'''<div class="scroll" tabindex="0" role="region" aria-label="{'대화' if chat else '동기화'} 시간">
      <table class="{'chat' if chat else 'sync'}"><thead><tr><th scope="col">측정 항목</th>{headings}</tr></thead>
      <tbody>{''.join(rows)}</tbody></table></div>'''


def screen_issue(row):
    return bool(row.get("violations") or row.get("overflow", 0) > 1 or row.get("errors"))


def screen_table(before, after):
    labels = {"ask": "대화", "wiki": "위키", "calendar": "달력", "stickies": "포스트잇",
              "sources": "자료", "dash": "대시보드", "agent": "에이전트", "stats": "통계", "settings": "설정"}
    old, new = (report.get("ui", {}).get("screens", []) for report in (before, after))
    views = list(dict.fromkeys(row["view"] for row in new + old))
    if not views:
        return ""

    def counts(screens, view, label):
        runs = [row for row in screens if row["view"] == view]
        issue = sum(screen_issue(row) for row in runs)
        color = "bad" if issue else "good"
        count = sum(len(row.get("violations", [])) for row in runs)
        result = f'<b class="{color}">{issue} / {len(runs)}</b>' if runs else "—"
        return (f'<td data-label="{label} 감지">{result}</td>'
                f'<td data-label="{label} 위반">{count if runs else "—"}</td>')

    rows = "".join(f'<tr><th scope="row">{esc(labels.get(view, view))}</th>'
                   f'{counts(old, view, "전")}{counts(new, view, "후")}</tr>' for view in views)
    return f'''<section id="screens"><h2>화면별 자동 점검</h2>
    <p>감지는 접근성 위반, 화면 너비 초과, 브라우저 오류 중 하나 이상이 발견된 조건 수를 전체 조건 수와 함께 표시합니다.
    위반은 각 조건에서 자동으로 발견된 접근성 규칙 위반 수를 더한 값입니다. 수동 검토 항목은 제외합니다.</p>
    <div class="scroll" tabindex="0" role="region" aria-label="화면별 자동 점검 결과"><table>
    <thead><tr><th>화면</th><th>개선 전 감지</th><th>개선 전 위반</th><th>개선 후 감지</th><th>개선 후 위반</th></tr></thead>
    <tbody>{rows}</tbody></table></div></section>'''


def sample_note(report):
    chat, sync = report.get("chat", {}), report.get("sync", {})
    screens = report.get("ui", {}).get("screens", [])
    fixture = chat.get("fixture_ms", {})
    counts = []
    if chat.get("samples"):
        counts.append(f'대화 {number(chat["samples"])}회 중 새로고침 후 시간 표시 {number(chat.get("timing_after_reload"))}회')
        if fixture:
            counts.append(f'모의 응답 {number(fixture.get("first"))} / {number(fixture.get("final"))}ms')
    if sync.get("samples"):
        counts.append(f'동기화 {len(sync["samples"])}회')
    if screens:
        counts.append(f'화면 {len(screens)}조건 중 접근성 위반·넘침·오류 감지 '
                      f'{sum(screen_issue(row) for row in screens)}조건')
    return " · ".join(counts) or "측정 기록 없음"


STYLE = """
*{box-sizing:border-box}
:root{--ink:#152c3c;--muted:#506575;--line:#dce4e4;--positive:#006956;--negative:#a53d20}
body{margin:0;background:#f3f6f6;color:var(--ink);font:15px/1.6 system-ui,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;
 font-variant-numeric:tabular-nums;word-break:keep-all;overflow-wrap:anywhere}
main{width:min(1110px,94%);margin:38px auto 64px}
header{background:#122e40;color:#fff;border-radius:22px;padding:32px 36px}
nav{display:flex;flex-wrap:wrap;gap:5px 18px;margin-top:16px}
nav a{color:#cff9f3;font-size:14px;text-underline-offset:4px;padding:3px 0}
nav a:focus-visible{outline-color:white}
header small{color:#8defcf;font-weight:750;letter-spacing:.12em}
h1,h2,p{margin:0}
h1{font-size:clamp(26px,4.3vw,42px);letter-spacing:-.045em;line-height:1.25;margin:12px 0}
h2{font-size:22px;letter-spacing:-.035em}
header p{color:#d0e3ed;font-size:14px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);border-top:1px solid #406071;margin-top:25px;padding-top:20px;gap:16px}
.stats b{display:block;color:white;font-size:28px;line-height:1.4}
.stats div:first-child b{color:#8defcf}
section{margin-top:20px;background:white;border:1px solid var(--line);border-radius:18px;padding:25px 28px}
section>p,footer{color:var(--muted);font-size:14px;margin-top:6px}
footer{padding:18px}
footer p{margin-top:8px}
.filters{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin:19px 0 4px}
button{font:inherit;font-size:14px;font-weight:650;color:var(--ink);background:white;border:1px solid #bdd0d5;
 border-radius:30px;padding:6px 14px;cursor:pointer}
button:hover{background:#eef6f6}
button[aria-pressed=true]{background:var(--ink);color:white;border-color:var(--ink)}
output{margin-left:auto;font-size:14px;color:var(--muted)}
.scroll{overflow:auto;margin-top:14px}
table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
th,td{padding:12px;text-align:right;border-bottom:1px solid var(--line);vertical-align:top}
th:first-child{text-align:left}
thead{background:#f1f5f6;color:#425969;font-size:13px}
tbody tr:last-child>*{border:0}
tbody tr:hover{background:#f6faf9}
details{white-space:normal;min-width:170px;max-width:340px}
summary{cursor:pointer;font-weight:700}
summary::marker{color:#617786}
details p,li{font-size:13px;color:var(--muted);font-weight:400;margin-top:9px;overflow-wrap:anywhere;word-break:normal}
ul{padding-left:16px;margin:0}
strong{font-size:16px;line-height:1.2}
.good{color:var(--positive)}
.bad{color:var(--negative)}
.track{display:block;margin:5px 0 0 auto;width:72px;height:4px;border-radius:3px;background:#e2eaec;overflow:hidden}
.track i{display:block;height:100%;background:currentColor}
.pill{font-weight:700;font-size:13px;border-radius:5px;background:#e4f5ef;padding:4px 9px}
.bad .pill{background:#feece5}
:focus-visible{outline:3px solid #0072b8;outline-offset:2px}
@media screen and (max-width:840px){
 .scroll{overflow:visible}
 table,tbody{display:block}
 thead{position:absolute;clip-path:inset(100%);width:1px;height:1px;overflow:hidden}
 tr:not([hidden]){display:grid;grid-template-columns:repeat(4,minmax(0,1fr));padding:12px 0;border-top:1px solid var(--line)}
 tbody tr>*{padding:4px 0;border:0;text-align:center}
 th{grid-column:1/-1}
 tr[data-tags] th{grid-column:1/4}
 tr[data-tags] td:last-child{grid-column:4;grid-row:1;text-align:right}
 tr[data-tags] td:nth-child(3){grid-column:span 2}
 table.chat tr{grid-template-columns:repeat(3,minmax(0,1fr))}
 table.chat td:nth-child(4){grid-column:1;grid-row:3}
 table.chat td:nth-child(5){grid-column:2;grid-row:3}
 table.chat td:nth-child(7){grid-column:3;grid-row:2}
 details{max-width:none;white-space:normal}
 td[data-label]::before{content:attr(data-label);display:block;color:var(--muted);font-size:12px}
 .track{margin:3px auto 0}
}
@media screen and (max-width:680px){
 main{margin-top:12px}header,section{padding:18px 16px;border-radius:14px}.stats{grid-template-columns:1fr 1fr}
 .stats b{font-size:23px}tbody tr>*{padding:5px 0}h2{font-size:19px}footer{padding:10px}
 button{padding:6px 11px}details{min-width:128px}output{width:100%}
}
@media print{
 body{background:white}main{width:100%;margin:0}header,section{padding:12px}header{print-color-adjust:exact}
 table{font-size:10pt}.scroll{overflow:visible}th,td{padding:5px}.filters{display:none}
 tr{break-inside:avoid}h2{break-after:avoid}
}
"""


SCRIPT = """
const filters = document.querySelectorAll('button[data-filter]');
const rows = [...document.querySelectorAll('tr[data-tags]')];
for (const button of filters) button.addEventListener('click', () => {
  for (const option of filters) option.setAttribute('aria-pressed', String(option === button));
  const key = button.dataset.filter;
  let count = 0;
  for (const row of rows) {
    row.hidden = !row.dataset.tags.split(' ').includes(key);
    if (!row.hidden) count++;
  }
  document.querySelector('output').textContent = count ? count + '개 영역 표시' : '해당 영역 없음';
});
"""


def render(before, after):
    old, new = indexed(before), indexed(after)
    names = list(dict.fromkeys([*new, *old]))
    rows = "".join(score_row(name, old.get(name, {}), new.get(name, {})) for name in names)
    passed = sum(area["score"] > 90 for area in new.values())
    previous = sum(area["score"] > 90 for area in old.values())
    improved = sum(new[k]["score"] > old[k]["score"] for k in old.keys() & new.keys())
    lowest = min((area["score"] for area in new.values()), default=None)
    screens = screen_table(before, after)
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AskDB 품질 비교 보고서</title><style>{STYLE}</style></head>
<body><main>
<header><small>ASKDB　/　품질 검증</small><h1>개선 전후 비교</h1>
<p>비교 기준　{esc(before.get('commit') or '기록 없음')}　→　{esc(after.get('commit') or '기록 없음')}</p>
<div class="stats">
<div><p>개선 후 90점 초과</p><b>{passed} / {len(new)}개</b></div>
<div><p>개선 전 90점 초과</p><b>{previous} / {len(old)}개</b></div>
<div><p>점수가 오른 영역</p><b>{improved}개</b></div>
<div><p>개선 후 최저점</p><b>{number(lowest)}점</b></div></div>
<nav aria-label="바로 가기"><a href="#areas">영역별 점수</a><a href="#chat">대화 시간</a><a href="#sync">동기화 시간</a>
{'<a href="#screens">화면 점검</a>' if screens else ''}<a href="#method">측정 범위</a></nav></header>
<section id="areas"><h2>영역별 검증 결과</h2>
<p>영역 이름을 누르면 두 시점의 검사 내역이 열립니다. 표의 검사 건수는 개선 후 기준입니다.</p>
<div class="filters" role="group" aria-label="영역 필터">
<button data-filter="all" aria-pressed="true">전체</button><button data-filter="low" aria-pressed="false">미달·미측정</button>
<button data-filter="up" aria-pressed="false">점수 상승</button><button data-filter="issues" aria-pressed="false">확인 필요</button>
<output aria-live="polite">{len(names)}개 영역 표시</output></div>
<div class="scroll" role="region" aria-label="품질 점수" tabindex="0">
<table><thead><tr><th>검증 영역</th><th>개선 전</th><th>개선 후</th><th>차이</th><th>모듈</th>
<th>통과</th><th>실패</th><th>건너뜀</th><th>판정</th></tr></thead><tbody>{rows}</tbody></table></div>
<p>모듈별 통과율의 산술평균에 100을 곱합니다. 통과율의 분모에는 건너뛴 검사도 포함합니다.
실패가 있거나 핵심 검사를 건너뛰면 최대 89점입니다. 90점을 초과해야 목표를 달성합니다.</p></section>
<section id="chat"><h2>대화 응답 시간</h2>
<p>전송을 누른 시점부터 측정한 밀리초(ms)입니다. p50은 중앙값이며 p95는 측정값의 95% 이상이 이 시간 안에 끝났다는 뜻입니다.
추가 시간은 모의 응답 지연을 뺀 값입니다. 차이는 개선 후 p95에서 개선 전 p95를 뺀 값입니다.</p>
{timing_table(before.get("chat", {}), after.get("chat", {}), chat=True)}</section>
<section id="sync"><h2>자료 동기화 시간</h2>
<p>로컬 파일을 읽고 데이터베이스에 반영하기까지 걸린 시간의 중앙값(ms)입니다. 음수 차이는 시간 단축을 뜻합니다.</p>
{timing_table(before.get("sync", {}), after.get("sync", {}), chat=False)}</section>
{screens}
<footer id="method"><h2>측정 범위와 한계</h2>
<p><b>개선 전</b>　{sample_note(before)}</p><p><b>개선 후</b>　{sample_note(after)}</p>
<p>점수는 자동 검사 통과율을 나타냅니다. 사용자 만족도와 디자인 선호도는 별도 사용자 조사가 필요합니다.
로컬 환경에서 모의 AI 응답과 합성 파일로 측정했습니다. 실제 AI 서비스의 지연, Windows Outlook 연결과 PST 읽기 성능은 환경에 따라 달라집니다.
기기 부하와 검사 구성의 차이도 비교에 영향을 줍니다. 화면 검사에서 색상 대비 등 자동 판정을 보류한 항목은 별도 검토가 필요합니다. 표의 시간 목표는 개선 후 기준이며 대시는 측정값이나 목표가 없는 항목입니다.</p></footer>
</main><script>{SCRIPT}</script></body></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.output.resolve() in (args.before.resolve(), args.after.resolve()):
        parser.error("출력 파일은 입력 파일과 다른 경로를 사용하세요.")
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in (args.before, args.after)]
    args.output.write_text(render(*reports), encoding="utf-8")


if __name__ == "__main__":
    main()
