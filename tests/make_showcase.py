"""Seed a project with the conversations the browser QA looks at (design §12, work order Q1).

    python tests/make_showcase.py <project folder>

The folder becomes an askdb project if it is not one yet. Stop the web server first: it is the
only writer of the conversation index. Each run adds another set. Not collected by pytest.
"""
from __future__ import annotations

import datetime as dt
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from askdb.chats import ChatStore  # noqa: E402
from askdb.config import Project  # noqa: E402

FENCE = "```"


def fenced(lang: str, body: str, mark: str = FENCE) -> str:
    return f"{mark}{lang}\n{body.strip(chr(10))}\n{mark}"


def entry(question: str, text: str = "", **fields) -> dict:
    return {"id": uuid.uuid4().hex[:8], "question": question,
            "at": dt.datetime.now().isoformat(timespec="seconds"), "text": text,
            "assumptions": [], "clarification": None, "sql": None, "result": None, "chart": None,
            "queries": [], "tokens": {"in": 0, "out": 0}, "artifact": None, "error": None,
            "backend": "OpenCode", "model": "corp/llm-a", "seconds": 72.4, "digest": text[:200] or None,
            "sources": [], **fields}


REGIONS = ["서울", "경기", "부산", "대구", "인천", "광주", "대전", "울산"]
SALES = [128_400_000, 96_300_500, 55_120_000, 31_000_000, 42_750_000, 18_900_000, 21_300_000, 15_050_000]
RESULT = {"columns": ["지역", "매출", "주문수", "환불률"],
          "rows": [[r, s, s // 41_000, round(1.2 + i * .35, 2)] for i, (r, s) in enumerate(zip(REGIONS, SALES))],
          "truncated": False}
CHART = {"type": "bar", "title": "지역별 매출", "x": REGIONS, "series": [{"name": "매출", "values": SALES}]}
MONTHS = [f"2026-{m:02d}" for m in range(1, 12)]
LINES = {"type": "line", "title": "월별 매출과 목표", "x": MONTHS,
         "series": [{"name": "매출", "values": [70 + (i * 13) % 31 for i in range(11)]},
                    {"name": "목표", "values": [80 + i for i in range(11)]}]}
LONG = {"columns": ["번호", "고객", "금액", "메모"],
        "rows": [[i, f"고객 {i:02d}", 12_345 * i,
                  None if i % 7 == 0 else "아주 긴 메모는 표 안에서 줄을 바꿔야 합니다 " * (3 if i % 9 == 0 else 1)]
                 for i in range(1, 61)],
        "truncated": False}
SQL = """SELECT region AS 지역, sum(amount) AS 매출, count(*) AS 주문수  -- 지난달
FROM shop.orders
WHERE ordered_at >= date_trunc('month', current_date) - INTERVAL 1 MONTH
GROUP BY ALL
ORDER BY 매출 DESC;"""

CODE = {
    "sql": SQL,
    "python": '''import csv
from pathlib import Path

@staticmethod
def total(path: Path, column: str = "amount") -> float:
    """합계를 구한다."""
    with open(path, encoding="utf-8") as file:
        return sum(float(row[column] or 0) for row in csv.DictReader(file))  # 빈 값은 0
''',
    "javascript": '''// 합계
const total = (rows) => rows.reduce((sum, { amount = 0 }) => sum + amount, 0);
console.log(`합계 ${total([{ amount: 1_000 }])}`, /\\d+/g.test("12"));
''',
    "typescript": '''interface Order { id: number; amount: number | null }
export async function load(url: string): Promise<Order[]> {
  const reply = await fetch(url);
  return (await reply.json()) as Order[];
}''',
    "json": '''{"region": "서울", "amount": 128400000, "ok": true, "tags": [null, -1.5e3]}''',
    "xml": '''<!-- 설정 -->
<report title="매출" lang="ko">
  <chart type="bar" series="1"/>
</report>''',
    "css": '''/* 카드 */
.card > h2:hover { --gap: 8px; margin: 0 auto var(--gap); color: #1D4ED8 !important; }
@media (max-width: 480px) { .card { display: none; } }''',
    "bash": '''#!/bin/sh
for f in "$HOME"/data/*.csv; do
  echo "${f##*/}: $(wc -l < "$f")"  # 줄 수
done
askdb sync ./shop --no-pull''',
    "java": '''public final class Total {
    @Override
    public String toString() {
        long sum = java.util.stream.LongStream.of(1, 2, 3).sum(); // 6
        return "합계 " + sum;
    }
}''',
}

MARKDOWN = "\n\n".join([
    "# 제목 1: Markdown 전체 모음",
    "문단의 한 줄 바꿈은\n그대로 줄 바꿈입니다. **굵게**, *기울임*, __굵게__, _기울임_, ~~취소선~~, `inline code`, "
    "snake_case_name 은 그대로입니다. \\*별표\\* 는 이스케이프합니다.",
    "## 제목 2: 링크와 이미지",
    "[설명이 있는 링크](https://example.com/report?q=1) · <https://example.com/angle> · https://example.com/bare · "
    "<mailto:team@example.com> · [허용하지 않는 주소](javascript:alert(1)) · ![외부 이미지](http://askdb.invalid/a.png)",
    "태그와 엔티티는 입력한 그대로 보입니다: <b>bold</b> <script>alert(1)</script> &amp; &lt;",
    "### 제목 3: 목록",
    "- 첫째 항목\n- 둘째 항목\n  - 안쪽 항목\n    1. 더 안쪽 번호\n    2. 두 번째\n- [ ] 할 일\n- [x] 끝낸 일",
    "3. 세 번째에서 시작\n4. 네 번째",
    "#### 제목 4: 인용과 구분선",
    "> 인용한 문단입니다.\n> 두 번째 줄.\n>\n> > 중첩 인용\n> - 인용 안의 목록",
    "---",
    "##### 다섯 단계 제목은 4단계로 보입니다",
    "| 왼쪽 | 가운데 | 오른쪽 | 숫자 열 | 긴 설명 |\n|:---|:---:|---:|---|---|\n"
    "| 서울 | `A` | 10 | 1,234,000원 | 이 칸은 서른두 글자를 넘겨서 줄이 바뀌어야 하는 긴 설명입니다 |\n"
    "| 부산 | **B** | 2,000 | 12.5% | 짧음 |\n| 대구 | [C](https://example.com) | -3 | - | a \\| b |",
    "## 코드",
    *(fenced(lang, body) for lang, body in CODE.items()),
    fenced("", "언어가 없는 블록\n    들여쓰기 유지", "~~~"),
    fenced("text", "\n".join(f"{i:02d} 24줄이 넘는 블록은 펼치기가 있습니다 " + "가로로 긴 줄 " * (6 if i == 3 else 0)
                             for i in range(1, 41))),
])

PAGE = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="1;url=http://askdb.invalid/refreshed">
<style>
  body { margin: 0; padding: 24px; font-family: system-ui, sans-serif; background: #f5f6f8; color: #14171c; }
  .cards { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  .card { background: #fff; border: 1px solid #e2e5ea; border-radius: 8px; padding: 16px; }
  .card b { display: block; font-size: 24px; color: #1d4ed8; }
</style>
</head>
<body>
  <h1>지난달 요약</h1>
  <div class="cards">
    <div class="card">매출<b>4.1억</b></div>
    <div class="card">주문<b>9,980</b></div>
    <div class="card" style="border-color:#1d4ed8">환불률<b>1.9%</b></div>
  </div>
  <p id="probe">스크립트는 실행되지 않았습니다.</p>
  <script>document.getElementById("probe").textContent = "실패: 스크립트가 실행되었습니다";</script>
  <p>외부 이미지: <img src="http://askdb.invalid/blocked.png" alt="(불러오지 않음)" width="120" height="40"></p>
  <p><a href="http://askdb.invalid/clicked">눌러도 이동하지 않는 링크</a></p>
</body>
</html>"""

HTML = "\n\n".join([
    "요청하신 페이지입니다. 첫 번째는 완결된 문서이고 두 번째는 조각입니다.",
    fenced("html", PAGE),
    fenced("html", '<h2 style="color:#0b6b2a">조각</h2>\n<p>doctype 없이 감싸서 보여 줍니다.</p>'),
])

SLIDES = "\n\n".join([
    "발표 자료를 만들었습니다.",
    fenced("slides", """# 11월 매출 보고
영업팀 · 2026년 12월

---

# 핵심 요약
- 매출 **4.1억 원**, 전월 대비 *+8%*
- 서울과 경기가 55%
  - 서울 `1.28억`
    - 강남권이 대부분
- 환불률은 [기준](https://example.com) 안

---

# 지역별 차트
{{chart}}

---

# 지역별 표
{{table}}

---

# 다음 달 할 일
1. 부산 재고 확인
2. 환불 원인 분류
3. 목표 다시 계산
4. 광고 예산 조정
5. 신규 지점 검토
6. 가격표 정리
7. 일곱 번째 항목
8. 여덟 번째 항목은 다음 장으로 넘어갑니다

---

# 쿼리
""" + fenced("sql", SQL), FENCE + "`"),
])

SOURCES = [{"source": "docs", "path": f"policy/refund-{i}.md", "lines": f"{i * 10}-{i * 10 + 12}"}
           for i in range(1, 8)]

SHOWCASE = [
    entry("Markdown 구성 요소와 언어별 코드를 모두 보여줘", MARKDOWN),
    entry("지난달 요약을 HTML 화면으로 만들어줘", HTML),
    entry("지난달 지역별 매출을 발표 자료로 만들어줘", SLIDES, result=RESULT, chart=CHART, sql=SQL,
          queries=[SQL, "SELECT count(*) FROM shop.orders"], tokens={"in": 18_230, "out": 2_104}),
    entry("지난달 지역별 매출을 표로 보여줘", "## 요약\n- 서울이 가장 큽니다.\n- 대전과 울산은 작습니다.",
          result=RESULT, chart=CHART, sql=SQL, queries=[SQL], assumptions=["지난달은 2026년 11월입니다.", "환불은 뺐습니다."],
          sources=SOURCES),
    entry("월별 매출을 목표와 비교해줘", "목표를 넘긴 달은 많지 않습니다.", chart=LINES, sql=SQL, queries=[SQL]),
    entry("고객 목록 60건을 보여줘", "전체 목록입니다.", result=LONG, sql="SELECT * FROM shop.customers LIMIT 60",
          queries=["SELECT * FROM shop.customers LIMIT 60"], seconds=8.0),
    entry("이번 달 주문은 몇 건이야?", "", result={"columns": ["주문 수"], "rows": [[9980]], "truncated": False},
          sql="SELECT count(*) AS \"주문 수\" FROM shop.orders", queries=["SELECT count(*) FROM shop.orders"], seconds=5.2),
    entry("매출 알려줘", "", clarification="총매출과 순매출 중 어느 쪽을 말씀하시나요?", digest="확인 질문"),
    entry("작년 매출도 비교해줘", error="AI 서비스에 연결할 수 없습니다. 네트워크를 확인하세요.", digest=None,
          queries=["SELECT max(ordered_at) FROM shop.orders"], seconds=14.0),
    entry("전체 로그를 전부 분석해줘", error="중지했습니다.", digest=None, seconds=33.0),
]


def seed(root: Path) -> str:
    project = Project(root)
    if not project.config_path.exists():
        project.init()
    store = ChatStore(project)

    def chat(title: str, parent: str | None, entries: list[dict], pinned: bool = False) -> str:
        cid = store.create("chat", parent, title)["id"]
        for item in entries:
            store.append(cid, item)
        if pinned:
            store.update(cid, pinned=True)
        return cid

    report = store.create("folder", None, "분기 보고")["id"]
    quarter = store.create("folder", report, "2026 Q4")["id"]
    trials = store.create("folder", None, "실험")["id"]
    store.create("folder", trials, "빈 폴더")
    chat("월별 매출 추이", quarter, [entry("월별 매출 추이를 보여줘", "추이입니다.", chart=LINES)])
    chat("환불 원인", report, [entry("환불이 많은 이유는?", "- 배송 지연\n- 파손", sources=SOURCES[:2])])
    chat("재고 회전", trials, [entry("재고 회전율을 알려줘", "회전율은 **4.2** 입니다.")])
    chat("주간 점검", None, [entry("이번 주 점검 항목", "- [ ] 동기화\n- [x] 기준 확인")], pinned=True)
    chat("제목이 아주 긴 대화는 탐색기와 상단 경로에서 말줄임표로 줄여서 보여야 합니다", quarter, [])
    folder = store.create("folder", None, "쇼케이스")["id"]
    return chat("화면 요소 모음", folder, SHOWCASE)


def main(argv: list[str]) -> None:
    if len(argv) != 1:
        raise SystemExit("usage: python tests/make_showcase.py <project folder>")
    root = Path(argv[0]).expanduser().resolve()
    cid = seed(root)
    print(f"{root}\n#/{root.name}/ask/{cid}")


if __name__ == "__main__":
    main(sys.argv[1:])
