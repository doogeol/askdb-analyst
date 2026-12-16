"""Made-up texts for tests/test_koguard.py: Qwen-style drift, clean Korean answers, normal sentences.
Every sample here was written for these tests; none is copied from a real answer or document."""
from __future__ import annotations


def think(reasoning: str, answer: str) -> tuple[str, str]:
    """(what the model sent, the answer part a reader should see)."""
    return f"<think>\n{reasoning}\n</think>\n\n{answer}", answer


def plain(answer: str) -> tuple[str, str]:
    return answer, answer


def headed(reasoning: str, answer: str, final: str = "Final Answer") -> tuple[str, str]:
    return f"Thinking Process:\n{reasoning}\n\n{final}\n\n{answer}", answer


# --- detector corpus: (text, what detect must find: a script name or "garbage") ---------------------

def _cp1252(text: str) -> str:
    return text.encode("utf-8").decode("cp1252", errors="replace")


def _sjis(text: str) -> str:
    return text.encode("utf-8").decode("shift_jis", "ignore")


DETECTOR = [
    ("데이터를 分析한 결과입니다", "han"),
    ("매출이 增加했고 비용은 減少했습니다", "han"),
    ("이 방법은 非常 효과적입니다", "han"),
    ("결과는 とても 좋습니다", "kana"),
    ("이 값은 データ에서 왔습니다", "kana"),
    ("ｶﾀｶﾅ 반각 문자가 섞였습니다", "kana"),
    ("보고서는 Привет 라는 말로 시작합니다", "cyrillic"),
    ("고객 이름이 Иванов 로 저장됐습니다", "cyrillic"),
    ("지역 코드는 สวัสดี 입니다", "thai"),
    ("응답에 مرحبا 가 섞였습니다", "arabic"),
    ("이 열에는 नमस्ते 가 들어 있습니다", "devanagari"),
    ("매출�증가", "garbage"),
    ("매출​증가", "garbage"),
    ("매출‍증가", "garbage"),
    ("매출‮증가", "garbage"),
    ("매출⁦증가⁩", "garbage"),
    ("매출﻿증가", "garbage"),
    ("매출\ud800증가", "garbage"),
    ("매출\x07증가", "garbage"),
    ("결과: " + _cp1252("매출 증가") + " 확인", "garbage"),
    ("결과: " + _cp1252("데이터 분석") + " 확인", "garbage"),
    ("결과: " + _cp1252("매출 보고서") + " 확인", "garbage"),
    ("결과 " + _sjis("データ分析"), "garbage"),
    ("결과 " + _sjis("ファイル一覧"), "garbage"),
    ("좋아요 " * 8, "garbage"),
    ("같은 문장이 반복됩니다\n" * 4, "garbage"),
    ("하" * 15, "garbage"),
    ("가" * 130, "garbage"),
    ("x" * 150 + " 끝", "garbage"),
]
# Korean UTF-8 read as Shift-JIS comes out as half-width kana and odd 한자: found as stray runs
DETECTOR_SJIS_KOREAN = [_sjis("매출 증가"), _sjis("분기별 보고서")]
# phrases whose UTF-8 bytes all exist in cp1252, so the mojibake decodes back exactly
MOJIBAKE_ROUND_TRIP = ["매출 보고서", "월별 매출", "보고서 요약"]


# --- the Qwen corpus: (sent, answer part) ----------------------------------------------------------

QWEN = [
    plain("데이터를 分析한 결과, 3분기 매출은 1,250억 원으로 전년 대비 8.4% 증가했습니다 [1]."),
    plain("주요 원인은 신규 고객 增加입니다. 특히 서울 지역에서 12% 늘었습니다 [2]."),
    plain("총 3个 지역에서 매출이 감소했습니다: 부산, 대구, 광주."),
    plain("이번 분기 매출 증가的 원인은 온라인 채널 비중 확대입니다."),
    plain("결과，매출은 1,200억 원입니다。 영업이익률은 7.5%입니다。"),
    think("The user wants the sales summary for 2024. I should add the quarters: 1100 + 1200 + 1250 + 1270.",
          "2024년 매출은 4,820억 원입니다 [1]."),
    headed("1. Identify the metric.\n2. Compare with last year (2023).",
           "전년 대비 매출은 6.2% 증가했습니다 [3]."),
    ("**Final Answer**\n\n고객 이탈률은 2.1%로 낮아졌습니다.", "고객 이탈률은 2.1%로 낮아졌습니다."),
    ("## Final Answer\n\n재고 회전율은 연 5.3회입니다 [2].", "재고 회전율은 연 5.3회입니다 [2]."),
    ("Final Answer: 평균 주문 금액은 48,000원입니다.", "평균 주문 금액은 48,000원입니다."),
    plain("이 지표는 とても重要です。 매출 성장률은 4.5%입니다."),
    plain("분석 결과는 다음과 같습니다：\n\n| 지역 | 매출 |\n|---|---|\n| 서울 | 520 |\n| 부산 | 310 |\n"),
    plain("```sql\nSELECT region, SUM(amount) AS 合计 FROM sales GROUP BY region;\n```\n위 쿼리로 地域별 합계를 구했습니다."),
    plain("我们는 2개의 시나리오를 검토했습니다."),
    plain("因此 마케팅 예산을 15% 늘리는 것을 권장합니다."),
    plain("用户 수는 32만 명으로 增长했습니다 [1]."),
    think("Let me check the numbers: 120 + 30 = 150.", "총합은 150건입니다."),
    plain("월별 추이는 다음과 같습니다（단위：억 원）：1월 120，2월 135，3월 150。"),
    plain("전환율은 3.2%이며, 이는 業界 평균보다 높습니다."),
    plain("고객 세그먼트는 3种으로 나뉩니다."),
    plain("이 보고서는 5页 분량입니다."),
    plain("데이터베이스 연결 시간은 평균 2.5秒입니다."),
    think("用户想知道第四季度的目标是否达成。", "요약하면, 4분기 매출 目標를 달성했습니다."),
    ("Thinking Process:\n- The question asks about churn.\n- Data comes from the customers table.\n\n"
     "고객 이탈은 주로 30대에서 발생했습니다 [1].", "고객 이탈은 주로 30대에서 발생했습니다 [1]."),
    plain("결론적으로 비용 削減이 필요합니다."),
    plain("매출 상위 5개 제품은 다음과 같습니다、\n1. Galaxy S24\n2. iPad Air"),
    plain("API 응답 시간이 300ms에서 120ms로 改善되었습니다 [4]."),
    plain("이 방법은 效率的입니다."),
    plain("추천 사항：\n- 재고를 10% 줄이기\n- 광고 예산 再配分"),
    plain("ご確認ください. 매출 데이터는 2024-03-31 기준입니다."),
    plain("`orders.amount` 컬럼 기준으로 총 매출은 9,870만 원입니다. 이는 前月 대비 3% 증가입니다."),
    think("I need to answer in Korean.", "**Final Answer**\n\n신규 가입자는 1,024명입니다."),
    plain("고객 만족도는 4.6점（5점 만점）입니다。"),
    plain("分析 결과 요약:\n- 매출 12% 증가\n- 비용 3% 감소"),
    plain("해당 기간 동안 주문 건수는 3,400件입니다."),
    plain("이 그래프는 매출의 季節性을 보여줍니다."),
    plain("정확도는 92.3%입니다。参考：https://example.com/report [2]"),
    ("## Thinking Process\n\nThe user asks which branches declined. Branch data for 2024 Q3.\n\n"
     "Final Answer:\n\n**요약**: 3개 지점에서 매출이 감소했습니다 [1][2].",
     "**요약**: 3개 지점에서 매출이 감소했습니다 [1][2]."),
    think("Okay, so the user is asking about inventory. Let me think step by step.\n1. Check stock levels\n2. Compare",
          "재고 부족 품목은 총 7개입니다. 우선 순위는 다음과 같습니다。\n\n| 품목 | 재고 |\n|---|---|\n"
          "| A-100 | 3 |\n| B-200 | 0 |"),
    plain("이 결과는 統計的으로 유의미합니다 (p < 0.05)."),
]

# a few of them, with exactly what the deterministic pass must give
QWEN_EXPECTED = {
    0: "데이터를 분석한 결과, 3분기 매출은 1,250억 원으로 전년 대비 8.4% 증가했습니다 [1].",
    2: "총 3개 지역에서 매출이 감소했습니다: 부산, 대구, 광주.",
    3: "이번 분기 매출 증가의 원인은 온라인 채널 비중 확대입니다.",
    4: "결과, 매출은 1,200억 원입니다. 영업이익률은 7.5%입니다.",
    5: "2024년 매출은 4,820억 원입니다 [1].",
    7: "고객 이탈률은 2.1%로 낮아졌습니다.",
    13: "우리는 2개의 시나리오를 검토했습니다.",
    19: "고객 세그먼트는 3종으로 나뉩니다.",
    20: "이 보고서는 5쪽 분량입니다.",
    21: "데이터베이스 연결 시간은 평균 2.5초입니다.",
    22: "요약하면, 4분기 매출 목표를 달성했습니다.",
    24: "결론적으로 비용 삭감이 필요합니다.",
    26: "API 응답 시간이 300ms에서 120ms로 개선되었습니다 [4].",
    27: "이 방법은 효율적입니다.",
    34: "해당 기간 동안 주문 건수는 3,400건입니다.",
    35: "이 그래프는 매출의 계절성을 보여줍니다.",
    39: "이 결과는 통계적으로 유의미합니다 (p < 0.05).",
}


# --- clean Korean answers: process() must leave each byte-identical ---------------------------------

CLEAN_ANSWERS = [
    "## 3분기 매출 요약\n\n3분기 매출은 1,250억 원으로 전년 대비 8.4% 증가했습니다 [1].",
    "주요 지표는 다음과 같습니다.\n\n| 지표 | 값 |\n|---|---|\n| 매출 | 1,250억 원 |\n| 영업이익 | 94억 원 |\n| 이익률 | 7.5% |",
    "```sql\nSELECT region, SUM(amount) AS total\nFROM sales\nWHERE sold_at >= '2024-07-01'\nGROUP BY region;\n```\n\n위 쿼리는 지역별 합계를 구합니다.",
    "Python에서는 `pandas.read_csv()`로 파일을 읽은 뒤 `df.groupby('region')`으로 묶으면 됩니다.",
    "DuckDB는 단일 파일 데이터베이스라서 설치 없이 `duckdb.connect('sales.db')`로 바로 열 수 있습니다 [2].",
    "Kubernetes 클러스터의 노드는 총 12대이며, 평균 CPU 사용률은 63%입니다.",
    "응답 시간은 평균 120ms, 95백분위 340ms입니다. 목표치인 500ms 안에 들어옵니다.",
    "- 서울: 520억 원\n- 부산: 310억 원\n- 대구: 180억 원\n\n세 지역의 합은 1,010억 원입니다.",
    "자세한 내용은 https://example.com/reports/2024-q3 에서 볼 수 있습니다 [3].",
    "> 고객 만족도는 4.6점으로 조사됐다.\n\n인용한 문장처럼 만족도는 높은 편입니다 [1].",
    "Galaxy S24와 iPhone 15의 판매량 차이는 약 2만 대입니다.",
    "보고서 파일은 `reports/2024/q3_summary.xlsx`에 저장했습니다.",
    "1. 데이터를 불러옵니다.\n2. 결측값을 제거합니다.\n3. 지역별로 집계합니다.",
    "재고 회전율은 연 5.3회로, 업계 평균 4.8회보다 높습니다 [2].",
    "이번 달 신규 가입자는 1,024명이며 지난달보다 12% 늘었습니다.",
    "```python\ndef total(rows):\n    return sum(r['amount'] for r in rows)\n```\n\n이 함수는 금액의 합을 돌려줍니다.",
    "```mermaid\ngraph TD\n  A[주문] --> B[결제]\n  B --> C[배송]\n```\n\n주문은 결제와 배송 단계를 거칩니다.",
    "온도는 섭씨 23.5도, 습도는 45%로 기록됐습니다.",
    "서버 디스크 사용량은 1.2TB 중 870GB입니다.",
    "분석 기간은 2024년 1월 1일부터 2024년 9월 30일까지입니다.",
    "**요약**: 매출은 늘었고 비용은 줄었습니다. 영업이익은 22% 증가했습니다 [1][2].",
    "고객 ID `C-10023`의 주문 내역은 총 14건입니다.",
    "`sales.amount` 컬럼과 `sales.region` 컬럼을 기준으로 계산했습니다.",
    "API 호출 한도는 분당 600회이고, 초과하면 HTTP 429 응답이 옵니다.",
    "Excel 파일의 시트는 3개이며 각각 1월, 2월, 3월 데이터입니다.",
    "### 권장 사항\n\n- 광고 예산을 10% 늘립니다.\n- 재고를 15% 줄입니다.\n- 고객 응대 시간을 단축합니다.",
    "Slack 알림은 매일 오전 9시에 보내집니다.",
    "PostgreSQL 15에서 `EXPLAIN ANALYZE`를 실행하면 실행 계획과 실제 시간이 함께 나옵니다.",
    "전환율(conversion rate)은 3.2%입니다.",
    "매출 상위 3개 제품은 A-100, B-200, C-300입니다.",
    "이 차트는 월별 매출 추이를 보여 줍니다.\n\n```chart\n{\"type\": \"line\", \"x\": [\"1월\", \"2월\"], \"y\": [120, 135]}\n```",
    "평균 주문 금액은 48,000원이고, 중앙값은 39,500원입니다.",
    "GitHub Actions 워크플로는 `push` 이벤트마다 실행됩니다.",
    "작년 대비 비용은 -3.4% 변했습니다.",
    "로그 파일 `/var/log/app/error.log`에서 오류 27건을 찾았습니다.",
    "AWS S3 버킷 용량은 4.5TB이며 월 비용은 약 110달러입니다.",
    "설문 응답자는 총 312명이고, 그중 58%가 만족한다고 답했습니다.",
    "보고서의 결론은 '온라인 비중 확대'입니다 [4].",
    "```python\nfor i in range(3):\n    print(i)\n    print(i)\n    print(i)\n```\n\n같은 줄을 세 번 쓰는 예입니다.",
    "Tableau 대시보드는 매주 월요일에 새로 고쳐집니다.",
]
assert len(CLEAN_ANSWERS) == 40


# --- 200 normal Korean sentences ------------------------------------------------------------------

_HAND = [
    "오늘 회의는 오후 3시에 시작합니다.",
    "API 문서는 사내 위키에 올려 두었습니다.",
    "SQL 쿼리를 실행하기 전에 백업을 확인하세요.",
    "Python 3.12로 올린 뒤 테스트가 모두 통과했습니다.",
    "DuckDB로 1,000만 행을 집계하는 데 2.3초가 걸렸습니다.",
    "Kubernetes 배포는 매주 목요일에 진행합니다.",
    "이 기능은 2024년 11월 15일에 출시됐습니다.",
    "매출 데이터는 https://example.com/data 에서 받을 수 있습니다.",
    "파일 크기는 약 25MB입니다.",
    "서버 응답 시간이 평균 85ms로 줄었습니다.",
    "고객 문의는 하루 평균 140건입니다.",
    "신규 기능에 대한 피드백을 모으고 있습니다.",
    "보고서 초안을 금요일까지 보내 주세요.",
    "데이터 품질 점검 결과 이상치가 12개 발견됐습니다.",
    "Docker 이미지를 다시 빌드해야 합니다.",
    "로그인 실패가 반복되면 계정이 잠깁니다.",
    "월간 활성 사용자는 32만 명입니다.",
    "이번 분기 목표는 매출 10% 성장입니다.",
    "Git 브랜치 이름은 feature/sales-report로 정했습니다.",
    "엑셀 파일을 CSV로 바꿔서 올려 주세요.",
    "모델 정확도는 검증 세트에서 91.4%였습니다.",
    "JSON 응답에 `status` 필드가 빠져 있습니다.",
    "배송 지연은 지난달보다 7% 줄었습니다.",
    "React 컴포넌트를 두 개로 나누었습니다.",
    "회의록은 공유 폴더에 저장했습니다.",
    "CPU 사용률이 80%를 넘으면 알림이 옵니다.",
    "이 표는 지역별 매출을 보여 줍니다.",
    "Jira 티켓 번호는 DATA-1234입니다.",
    "결제 실패율은 0.8%로 안정적입니다.",
    "다음 주 화요일에 데모를 진행합니다.",
    "온보딩 문서를 새 직원에게 전달했습니다.",
    "Redis 캐시 적중률은 96%입니다.",
    "고객 세그먼트를 다섯 개로 나누었습니다.",
    "이 지표는 매일 자정에 갱신됩니다.",
    "Spark 작업이 40분 걸렸습니다.",
    "보안 점검에서 문제가 발견되지 않았습니다.",
    "테스트 커버리지는 78%입니다.",
    "가격 인상은 내년 1월부터 적용됩니다.",
    "백엔드 팀과 일정을 다시 맞추었습니다.",
    "설문 응답률은 42%였습니다.",
    "Airflow DAG가 새벽 2시에 실행됩니다.",
    "광고 클릭률은 1.9%입니다.",
    "이 쿼리는 인덱스를 타지 않습니다.",
    "매장 수는 전국 128곳입니다.",
    "GPU 서버 두 대를 추가로 신청했습니다.",
    "환불 요청은 3영업일 안에 처리됩니다.",
    "Grafana 대시보드에 새 패널을 추가했습니다.",
    "재고가 50개 아래로 내려가면 주문합니다.",
    "이 문서는 2.1 버전입니다.",
    "원본 데이터는 수정하지 않았습니다.",
]
_SUBJECTS = ["매출", "비용", "영업이익", "주문 건수", "방문자 수", "전환율", "재고", "응답 시간", "가입자 수", "이탈률",
             "광고 비용", "평균 단가", "배송 건수", "문의 건수", "클릭 수"]
_PERIODS = ["1분기", "2분기", "3분기", "4분기", "상반기", "하반기", "지난달", "이번 주", "올해", "작년"]
_CHANGES = ["{n}% 증가했습니다.", "{n}% 감소했습니다.", "{n}% 안팎에서 움직였습니다.", "전년과 비슷했습니다.",
            "목표보다 {n}% 높았습니다.", "예상보다 {n}% 낮았습니다.", "API 기준으로 {n}% 늘었습니다.",
            "SQL로 다시 집계해도 {n}% 차이가 났습니다.", "Python 스크립트로 계산하면 {n}%입니다.",
            "DuckDB에서 확인한 값은 {n}%입니다."]


def _generated() -> list[str]:
    out, i = [], 0
    for subject in _SUBJECTS:
        for period in _PERIODS:
            change = _CHANGES[i % len(_CHANGES)].format(n=round(1.5 + (i * 7) % 23 + (i % 3) * 0.1, 1))
            out.append(f"{period} {subject}은(는) {change}")
            i += 1
    return out


NORMAL = _HAND + _generated()[:150]
assert len(NORMAL) == 200 and len(set(NORMAL)) == 200

# Japanese-source summaries: (text, evidence). Japanese words sit in 「」 or come from the evidence.
JAPANESE_SOURCE = [
    ("보고서는 「売上高」가 전년 대비 12% 증가했다고 밝혔습니다.", ()),
    ("원문 제목은 「データ分析の基礎」입니다.", ()),
    ("자료에서는 이 지표를 『営業利益率』이라고 부릅니다.", ()),
    ("회사는 “顧客満足度”를 핵심 지표로 삼았습니다.", ()),
    ("トヨタ自動車의 결산 발표에 따르면 영업이익은 5% 늘었습니다 [1].",
     ("トヨタ自動車は決算発表で営業利益が増加したと述べた。",)),
    ("東京電力ホールディングス는 전력 수요가 3% 줄었다고 보고했습니다.",
     ("東京電力ホールディングスの報告書によると、電力需要は減少した。",)),
    ("문서에 나오는 部品番号 목록은 총 24개입니다.", ("部品番号一覧: A-01 ... A-24",)),
    ("> 売上は前年比で増加した。\n\n인용문처럼 매출은 증가했습니다.", ()),
    ("「在庫回転率」은 연 6회로 계산됐습니다 [2].", ()),
    ("자료의 표 제목은 《月次売上推移》입니다.", ()),
]
