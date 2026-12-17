"""A realistic Korean chat answer ("entry") that holds every block kind the PowerPoint export has to
carry, deterministic pictures for it, and a classifier that says how each kind came out in a .pptx.

    entry(rows=40)       the fixture answer; every kind carries a unique ASCII marker (KINDS)
    pictures(ref)        the PNG bytes of a picture the entry names ({"chat": name} | {"read": sha, ...})
    KINDS                [(kind_key, 한국어, marker)] in a fixed order
    inventory(pptx)      {kind_key: status}; inventory(pptx, detail=True) -> {kind_key: {"status", "where"}}
    deck_facts(pptx)     slide count and size

No pytest tests in here: tests import it (BEFORE/AFTER evidence of the PPT redesign).

Classifier statuses (inventory):
    "native"      the marker is in a native PowerPoint object fitting the kind:
                    tables          a cell of a native table
                    charts          a native chart's title, categories or series names
                    kpi             a native chart / table, or an autoshape (a tile)
                    diagrams        the text of an autoshape, or a text box on a slide that is a drawing
                                    (>= 2 connectors or >= 3 drawing autoshapes, the code panel and thin
                                    accent bars not counted) -- the one layout engine lays diagram words
                                    as text boxes over its shapes
                    code_sql/python a text frame set in a monospace font (the intended panel)
                    text kinds      a non-monospace text frame (long_text_headings); a callout must sit in
                                    an autoshape panel, else it is "plain text"
                    keyword_marks   the marked word is on a slide without the literal `{{k:` and its run
                                    is bold, highlighted or coloured unlike the paragraph's other runs
    "picture"     the marker is in a picture's alt text (descr), title or name
    "plain text"  the marker is only in an ordinary text box with no special rendering
    "code text"   the marker is in a text frame that also shows source syntax (``` fences, graph TD,
                  flowchart, sequenceDiagram, stateDiagram, "nodes":, {"label", "type":, <svg, <!doctype,
                  <html, -->, ->>, [!warn, [!tip) or is set in a monospace font, for a kind that is not code;
                  for keyword_marks: the literal `{{k:` on a slide
    "notes only"  the marker is only in the speaker notes
    "missing"     the marker is nowhere in the file

When a marker is found several times the best status wins (native > picture > plain text > code text),
and every place is listed in detail["where"]. result_table_5 is only in an entry(rows=5) deck (its marker
is MKRESFIVE); a rows>5 deck carries result_table_40 (MKRESMANY).
"""
from __future__ import annotations

import hashlib
import io
import json

# ---- kinds -------------------------------------------------------------------------------------

KINDS = [
    ("result_table_5", "조회 결과 표(5행)", "MKRESFIVE"),
    ("result_table_40", "조회 결과 표(40행)", "MKRESMANY"),
    ("markdown_table", "본문 마크다운 표", "MKMDTAB"),
    ("chart_bar", "막대 차트(결과)", "MKBAR"),
    ("chart_line", "선 차트", "MKLINE"),
    ("chart_area", "영역 차트", "MKAREA"),
    ("chart_stacked", "누적 막대 차트", "MKSTACK"),
    ("chart_scatter", "산점도", "MKSCAT"),
    ("chart_donut", "도넛 차트", "MKDONUT"),
    ("kpi", "KPI 타일", "MKKPI"),
    ("flow_lr", "흐름도(좌→우)", "MKFLOWLR"),
    ("flow_tb", "흐름도(위→아래, 묶음)", "MKFLOWTB"),
    ("sequence", "시퀀스 다이어그램", "MKSEQ"),
    ("state", "상태 다이어그램", "MKSTATE"),
    ("box_diagram", "구조도(askdb 문법)", "MKBOX"),
    ("mermaid_subset", "diagram 블록의 mermaid", "MKSUBSET"),
    ("svg_block", "SVG 그림", "MKSVG"),
    ("code_sql", "SQL 코드", "MKSQL"),
    ("code_python", "파이썬 코드", "MKPY"),
    ("callout", "콜아웃(주의·팁)", "MKCALL"),
    ("picture", "본문 사진", "MKPIC"),
    ("long_text_headings", "긴 본문·제목", "MKLONG"),
    ("webapp", "웹 앱(html)", "MKWEBAPP"),
    ("related_pictures", "관련 사진 모음", "MKREL"),
    ("keyword_marks", "키워드 강조", "MKMARK"),
]
MARKER = {key: marker for key, _, marker in KINDS}
LABEL = {key: label for key, label, _ in KINDS}

CODE_KINDS = {"code_sql", "code_python"}
TABLE_KINDS = {"result_table_5", "result_table_40", "markdown_table"}
CHART_KINDS = {"chart_bar", "chart_line", "chart_area", "chart_stacked", "chart_scatter", "chart_donut"}
DIAGRAM_KINDS = {"flow_lr", "flow_tb", "sequence", "state", "box_diagram", "mermaid_subset", "svg_block"}
PICTURE_KINDS = {"picture", "related_pictures"}

# ---- pictures ----------------------------------------------------------------------------------


def _png(label: str, seed: int, size=(800, 500)) -> bytes:
    """A deterministic picture: a tinted field, a few shapes, a label."""
    from PIL import Image, ImageDraw

    w, h = size
    tint = ((seed * 67) % 156 + 80, (seed * 131) % 156 + 80, (seed * 29) % 156 + 80)
    image = Image.new("RGB", size, tint)
    draw = ImageDraw.Draw(image)
    for i in range(5):
        x = (seed * 53 + i * 151) % (w - 160)
        y = (seed * 97 + i * 89) % (h - 120)
        colour = ((tint[0] + 60 * i) % 256, (tint[1] + 40 * i) % 256, (tint[2] + 90 * i) % 256)
        if i % 2:
            draw.ellipse((x, y, x + 140, y + 100), fill=colour, outline=(20, 20, 20), width=3)
        else:
            draw.rectangle((x, y, x + 150, y + 90), fill=colour, outline=(20, 20, 20), width=3)
    draw.line((0, h - 40, w, 40), fill=(30, 30, 30), width=4)
    draw.rectangle((20, 20, 20 + 10 * len(label) + 20, 56), fill=(255, 255, 255))
    draw.text((30, 30), label, fill=(0, 0, 0))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


CHAT_NAMES = ["3f9a1c27b84d06e5a1c2.png", "a07e55d1c39b42f8e6d0.png"]
_CHAT = {name: _png(f"chat picture {i + 1}", i + 1) for i, name in enumerate(CHAT_NAMES)}
_EVIDENCE_PNG = _png("evidence picture", 11)
EVIDENCE_SHA = hashlib.sha256(_EVIDENCE_PNG).hexdigest()
_RELATED_PNGS = [_png(f"related picture {i + 1}", 21 + i) for i in range(3)]
RELATED_SHAS = [hashlib.sha256(b).hexdigest() for b in _RELATED_PNGS]
_READ = {EVIDENCE_SHA: _EVIDENCE_PNG, **dict(zip(RELATED_SHAS, _RELATED_PNGS))}


def pictures(ref) -> bytes | None:
    """The picture an image block names: {"chat": name} or {"read": sha, "source": ...}; None otherwise."""
    if not isinstance(ref, dict):
        return None
    if isinstance(ref.get("chat"), str):
        return _CHAT.get(ref["chat"])
    if isinstance(ref.get("read"), str):
        return _READ.get(ref["read"])
    return None


# ---- the entry ---------------------------------------------------------------------------------

REGIONS = ["서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종"]
COLUMNS = ["지역", "월", "매출(원)", "건수", "비율(%)", "비고"]


def _rows(count: int) -> list[list]:
    marker = MARKER["result_table_5"] if count <= 5 else MARKER["result_table_40"]
    out = []
    for i in range(count):
        sales = 1_000_000 * ((i * 37) % 90 + 10) + i * 1234
        out.append([REGIONS[i % 8], f"2026-{(i // 8) % 12 + 1:02d}", sales, (i * 13) % 200 + 20,
                    round(((i * 7) % 50 + 1) * 1.37, 2), f"기준점 {marker}" if i == 0 else ("확정" if i % 3 else "")])
    return out


def _bar(rows: list[list]) -> dict:
    totals = {r: 0 for r in REGIONS}
    for row in rows:
        totals[row[0]] += row[2]
    names = [r for r in REGIONS if totals[r]]
    return {"type": "bar", "title": f"지역별 매출 {MARKER['chart_bar']}", "x": names,
            "series": [{"name": "매출(원)", "values": [totals[r] for r in names]}], "xname": "지역"}


def _fence(lang: str, body) -> str:
    if not isinstance(body, str):
        body = json.dumps(body, ensure_ascii=False, indent=1)
    return f"```{lang}\n{body}\n```"


MONTHS = [f"{m}월" for m in range(1, 13)]
CHART_LINE = {"type": "line", "title": f"월별 매출 추이 {MARKER['chart_line']}", "x": MONTHS, "xname": "월",
              "series": [{"name": "2025년", "values": [120, 132, 128, 140, 151, 149, 160, 171, 168, 175, 182, 190]},
                         {"name": "2026년", "values": [130, 141, 150, 158, 166, 170, 181, 190, 197, 204, 212, 225]}]}
CHART_AREA = {"type": "area", "title": f"채널별 누적 방문 {MARKER['chart_area']}", "x": MONTHS[:8],
              "series": [{"name": "온라인", "values": [40, 44, 47, 52, 58, 61, 66, 70]},
                         {"name": "매장", "values": [30, 31, 29, 33, 35, 34, 36, 37]}]}
CHART_STACKED = {"type": "stacked", "title": f"지역별 상품군 매출 {MARKER['chart_stacked']}", "x": REGIONS[:6],
                 "series": [{"name": "가전", "values": [52, 31, 22, 27, 14, 18]},
                            {"name": "생활", "values": [33, 25, 19, 21, 12, 15]},
                            {"name": "식품", "values": [21, 18, 15, 16, 10, 11]}]}
CHART_SCATTER = {"type": "scatter", "title": f"광고비와 매출 {MARKER['chart_scatter']}", "xname": "광고비(백만원)",
                 "x": ["3", "5", "8", "10", "12", "15", "18", "21"], "xv": [3, 5, 8, 10, 12, 15, 18, 21],
                 "series": [{"name": "매출(억원)", "values": [11, 14, 19, 22, 23, 29, 31, 36]}]}
CHART_DONUT = {"type": "donut", "title": f"결제 수단 비중 {MARKER['chart_donut']}",
               "x": ["신용카드", "체크카드", "계좌이체", "간편결제", "휴대폰", "상품권", "포인트", "기타"],
               "series": [{"name": "비중", "values": [38, 21, 12, 15, 5, 4, 3, 2]}]}
KPI = [{"label": f"총매출 {MARKER['kpi']}", "value": 1234567890, "unit": "원", "delta": "+12.3%"},
       {"label": "주문 건수", "value": 48211, "unit": "건", "delta": "+4.1%"},
       {"label": "객단가", "value": 25607, "unit": "원", "delta": "-1.8%"},
       {"label": "반품률", "value": 2.4, "unit": "%", "delta": "-0.3%p"}]

FLOW_LR = f"""flowchart LR
  A[주문 접수 {MARKER['flow_lr']}] --> B[재고 확인]
  B --> C{{재고 있음?}}
  C -->|예| D[결제 승인]
  C -->|아니오| E[입고 요청]
  E --> F[공급사 발주]
  F --> B
  D --> G[출고 지시]
  G --> H[배송 시작]
  H --> I[배송 완료]"""

FLOW_TB = f"""flowchart TB
  subgraph S1[고객]
    A1[상품 검색 {MARKER['flow_tb']}] --> A2[장바구니 담기]
    A2 --> A3[주문서 작성]
    A3 --> A4[결제 요청]
    A4 --> A5[주문 완료 확인]
  end
  subgraph S2[주문 시스템]
    B1[주문 생성] --> B2[결제 검증]
    B2 --> B3{{승인됨?}}
    B3 -->|예| B4[주문 확정]
    B3 -->|아니오| B5[결제 실패 안내]
    B4 --> B6[출고 요청]
  end
  subgraph S3[물류센터]
    C1[피킹] --> C2[포장]
    C2 --> C3[송장 발행]
    C3 --> C4[택배 인계]
  end
  A4 --> B1
  B5 --> A3
  B4 --> A5
  B6 --> C1"""

SEQUENCE = f"""sequenceDiagram
  participant U as 사용자
  participant W as 웹 화면
  participant A as 주문 API
  participant D as 주문 DB
  U->>W: 주문 조회 요청 {MARKER['sequence']}
  activate W
  W->>A: GET /orders
  activate A
  Note right of A: 토큰 검사
  alt 토큰 유효
    A->>D: SELECT 주문 목록
    D-->>A: 주문 20건
  else 토큰 만료
    A-->>W: 401 다시 로그인
  end
  loop 다음 쪽이 있는 동안
    W->>A: 다음 쪽 요청
    A-->>W: 주문 20건
  end
  A-->>W: 주문 목록
  deactivate A
  W-->>U: 목록 표시
  deactivate W
  Note over U,W: 화면은 3초마다 새로 고침"""

STATE = f"""stateDiagram-v2
  [*] --> Draft
  Draft: 작성 중
  Submitted: 제출됨
  Review: 검토 중
  Approved: 승인됨
  Rejected: 반려됨
  Closed: 종결
  Draft --> Submitted: 제출 {MARKER['state']}
  Submitted --> Review: 담당자 배정
  Review --> Approved: 승인
  Review --> Rejected: 반려
  Rejected --> Draft: 다시 작성
  Approved --> Closed: 정산 완료
  Closed --> [*]"""

BOX = f"""제목: 주문 플랫폼 구조
[화면] #blue
web: 웹 화면 | 고객 주문
app: 모바일 앱
admin: 관리자 화면 @actor
[서버] #green
api: 주문 API {MARKER['box_diagram']} #강조
pay: 결제 모듈 | 외부 PG 연동
noti: 알림 서비스
[저장소] #orange
db: 주문 DB @data
cache: 캐시 @data
pg: PG사 @external
web -> api: 주문 요청
app -> api
admin -> api: 관리
api -> pay
pay -> pg: 승인 요청
api -> db: 저장
api -> cache
api ~> noti: 알림"""

MERMAID_SUBSET = f"""graph TD
  S[요청 접수 {MARKER['mermaid_subset']}] --> V{{유효한가?}}
  V -->|예| P[처리]
  V -->|아니오| R[반려]
  P --> N[알림 발송]
  R --> N"""

SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 220" width="400" height="220">
  <rect x="0" y="0" width="400" height="220" fill="#ffffff"/>
  <text x="20" y="28" font-size="16" font-family="sans-serif">분기 매출 {MARKER['svg_block']}</text>
  <rect x="40" y="120" width="50" height="70" fill="#3b6fd8"/>
  <rect x="130" y="90" width="50" height="100" fill="#3b6fd8"/>
  <rect x="220" y="60" width="50" height="130" fill="#3b6fd8"/>
  <rect x="310" y="40" width="50" height="150" fill="#e07b39"/>
  <path d="M65 115 L155 85 L245 55 L335 35" stroke="#222" stroke-width="2" fill="none"/>
  <text x="50" y="208" font-size="12">1분기</text><text x="140" y="208" font-size="12">2분기</text>
  <text x="230" y="208" font-size="12">3분기</text><text x="320" y="208" font-size="12">4분기</text>
</svg>"""

SQL = f"""-- 지역별 월 매출 집계 {MARKER['code_sql']}
WITH base AS (
    SELECT
        o.region            AS 지역,
        DATE_TRUNC('month', o.ordered_at) AS 월,
        SUM(o.amount)       AS 매출,
        COUNT(*)            AS 건수
    FROM orders o
    JOIN customers c ON c.id = o.customer_id
    WHERE o.ordered_at >= DATE '2026-01-01'
      AND o.ordered_at <  DATE '2027-01-01'
      AND o.status IN ('PAID', 'SHIPPED', 'DONE')
      AND c.is_test = FALSE
    GROUP BY 1, 2
),
total AS (
    SELECT 월, SUM(매출) AS 전체
    FROM base
    GROUP BY 월
)
SELECT
    b.지역,
    b.월,
    b.매출,
    b.건수,
    ROUND(100.0 * b.매출 / t.전체, 2) AS 비율
FROM base b
JOIN total t USING (월)
ORDER BY b.월, b.매출 DESC;"""

PYTHON = f"""# 월별 성장률 계산 {MARKER['code_python']}
import pandas as pd

def growth(frame: pd.DataFrame) -> pd.DataFrame:
    monthly = frame.groupby("월")["매출"].sum().sort_index()
    out = monthly.pct_change().mul(100).round(1)
    return out.rename("성장률(%)").to_frame()

if __name__ == "__main__":
    print(growth(pd.read_csv("매출.csv")))"""

WEBAPP = f"""<!doctype html>
<html lang="ko">
<head><meta charset="utf-8"><title>매출 계산기 {MARKER['webapp']}</title>
<style>body{{font-family:sans-serif;margin:2rem}} input{{width:8rem}}</style></head>
<body>
<h1>매출 계산기</h1>
<label>단가 <input id="p" type="number" value="25000"></label>
<label>수량 <input id="q" type="number" value="10"></label>
<p>합계: <b id="t"></b>원</p>
<script>
const f=()=>{{t.textContent=(p.value*q.value).toLocaleString('ko-KR')}};
p.oninput=q.oninput=f;f();
</script>
</body>
</html>"""

LONG_WORD = "초대형복합물류센터자동화설비통합운영관리시스템고도화사업추진전략수립및실행계획"  # 40+ chars, no space


def _text(rows: list[list]) -> str:
    m = MARKER
    md_table = "\n".join([
        "| 지역 | 1분기 매출(원) | 2분기 매출(원) | 증감(%) |",
        "|---|---:|---:|---:|",
        f"| 서울 {m['markdown_table']} | 1,204,000,000 | 1,331,000,000 | 10.5 |",
        "| 부산 | 604,000,000 | 588,000,000 | -2.6 |",
        "| 대구 | 410,500,000 | 452,100,000 | 10.1 |",
        "| 인천 | 398,000,000 | 421,000,000 | 5.8 |",
    ])
    picture = f"![사진 설명 {m['picture']}](images/{CHAT_NAMES[0]})"
    return "\n\n".join([
        f"{m['long_text_headings']} 2026년 지역별 매출은 전년 대비 12.3% 늘었습니다[1]. 서울과 대구가 증가를 이끌었고 "
        "부산은 소폭 줄었습니다. 아래에서 지역별·월별 흐름, 주문 처리 과정, 시스템 구조를 차례로 정리합니다.",
        f"{{{{k:{m['keyword_marks']} 핵심어}}}}는 {{{{n:12.3%}}}} 성장이며, {{{{w:주의}}}}할 점은 부산의 반품률입니다. "
        "나머지 지역은 계획 범위 안에 있습니다.",
        _fence("kpi", KPI),
        "## 1. 지역별 매출 현황",
        "지역별 매출은 서울이 가장 크고, 대구의 성장 속도가 가장 빠릅니다. 서울은 대형 매장 두 곳이 새로 문을 열면서 "
        "상반기에만 전년보다 18% 늘었고, 대구는 온라인 주문 비중이 40%를 넘으면서 객단가가 함께 올랐습니다. 부산은 "
        "여름철 태풍으로 물류가 두 차례 멈추면서 7월과 8월 매출이 줄었고, 이 영향이 연간 실적에도 남았습니다. 인천과 "
        "광주는 계획과 비슷한 수준을 유지했습니다[2].",
        md_table,
        "- 서울: 신규 매장 효과로 상반기 18% 증가\n- 대구: 온라인 비중 40% 돌파\n  - 객단가 6% 상승\n"
        "  - 재구매율 3%p 상승\n- 부산: 태풍 영향으로 7·8월 감소\n- 인천·광주: 계획 수준 유지",
        _fence("chart", CHART_LINE),
        _fence("chart", CHART_AREA),
        _fence("chart", CHART_STACKED),
        "## 2. 고객과 결제",
        f"광고비와 매출은 뚜렷한 양의 관계를 보입니다. 프로젝트 이름이 긴 경우 예: {LONG_WORD} 처럼 띄어쓰기 없이 이어진 "
        "낱말도 슬라이드에서 잘리지 않고 줄이 바뀌어야 합니다.",
        _fence("chart", CHART_SCATTER),
        _fence("chart", CHART_DONUT),
        "1. 신용카드 비중이 38%로 가장 큽니다.\n2. 간편결제가 15%로 빠르게 늘고 있습니다.\n"
        "3. 상품권·포인트·기타는 합쳐도 9%입니다.",
        f"> [!warn] 반품률 주의 {m['callout']}\n> 부산의 반품률이 4.1%로 전체 평균(2.4%)의 두 배에 가깝습니다.",
        "> [!tip] 개선 제안\n> 반품 사유 상위 3개(사이즈, 파손, 단순 변심)부터 줄이면 효과가 큽니다.",
        "## 3. 주문 처리 과정",
        "주문은 접수부터 배송 완료까지 아래 흐름을 따릅니다. 재고가 없으면 발주 뒤 다시 재고를 확인합니다.",
        _fence("mermaid", FLOW_LR),
        "고객·주문 시스템·물류센터가 주고받는 전체 과정입니다.",
        _fence("mermaid", FLOW_TB),
        _fence("mermaid", SEQUENCE),
        "결재 문서는 다음 상태를 거칩니다.",
        _fence("mermaid", STATE),
        "## 4. 시스템 구조",
        "주문 플랫폼은 화면·서버·저장소 세 층으로 나뉩니다.",
        _fence("diagram", BOX),
        _fence("diagram", MERMAID_SUBSET),
        _fence("svg", SVG),
        f"현장 사진입니다. {picture}",
        "## 5. 근거 쿼리와 계산",
        "집계에 쓴 쿼리입니다.",
        _fence("sql", SQL),
        "성장률은 다음 코드로 계산했습니다.",
        _fence("python", PYTHON),
        "## 6. 계산기",
        "단가와 수량으로 매출을 바로 계산해 볼 수 있습니다.",
        _fence("html", WEBAPP),
    ])


def entry(rows: int = 40) -> dict:
    """The fixture answer; `rows` rows in its result (5, 40 and 1000 are used)."""
    table = _rows(rows)
    return {
        "question": "2026년 지역별·월별 매출과 주문 처리 과정, 시스템 구조를 정리해 줘",
        "at": "2026-12-16T09:30:00+09:00",
        "text": _text(table),
        "result": {"columns": list(COLUMNS), "rows": table, "truncated": rows >= 1000},
        "chart": _bar(table),
        "sql": SQL,
        "evidence": [
            {"n": 1, "kind": "sql"},
            {"n": 2, "kind": "doc", "source": "wiki", "path": "매출/지역별 정의.md", "lines": "10-24"},
            {"n": 3, "kind": "image", "image": EVIDENCE_SHA, "source": "wiki", "path": "보고서/구조도.png"},
        ],
        "assumptions": ["매출은 결제 완료(PAID·SHIPPED·DONE) 주문만 셉니다.", "테스트 고객은 뺐습니다.",
                        "월은 주문 시각(KST) 기준입니다."],
        "images": [{"name": CHAT_NAMES[0], "width": 800, "height": 500},
                   {"name": CHAT_NAMES[1], "width": 800, "height": 500}],
        # 관련 그림 as relpics stores them (entry["related"]); a table item and a sensitive picture stay off the slides
        "related": [{"id": sha[:10], "kind": "image", "sha": sha, "hash": sha,
                     "doc": {"source": "wiki", "path": f"보고서/관련 {i + 1}.pptx", "name": f"관련 {i + 1}.pptx"},
                     "locator": {"page": i + 1, "unit": "슬라이드", "label": ""},
                     "caption": f"관련 사진 {i + 1} {MARKER['related_pictures']}", "alt": f"관련 사진 {i + 1}",
                     "score": 0.9, "why": ["text"], "w": 640, "h": 400, "sensitive": False, "thumb": None}
                    for i, sha in enumerate(RELATED_SHAS)]
                   + [{"id": "t1", "kind": "table", "table": 1, "doc": {"source": "wiki", "path": "a.pdf", "name": "a.pdf"},
                       "caption": "표", "sensitive": False},
                      {"id": "f" * 10, "kind": "image", "sha": "f" * 64, "doc": {"source": "hr", "path": "x.png", "name": "x.png"},
                       "caption": "민감한 그림", "w": 10, "h": 10, "sensitive": True}],
    }


# ---- the classifier ----------------------------------------------------------------------------

MONO_FONTS = ("consolas", "menlo", "courier", "monaco", "d2coding", "monospace", "sf mono", "lucida console")
SOURCE_HINTS = ("```", "graph td", "graph lr", "flowchart", "sequencediagram", "statediagram", '"nodes":',
                '{"label"', '"type":', "<svg", "<!doctype", "<html", "-->", "->>", "[!warn", "[!tip")
RANK = {"native": 0, "picture": 1, "plain text": 2, "code text": 3, "notes only": 4, "missing": 5}
EMU_IN = 914400


def _mono(frame) -> bool:
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            name = (run.font.name or "").lower()
            if run.text.strip() and any(m in name for m in MONO_FONTS):
                return True
    return False


def _has_source(text: str) -> bool:
    low = text.lower()
    return any(h in low for h in SOURCE_HINTS)


def _walk(shapes, group=None):
    """(shape, the outermost group it is in or None), groups opened."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk(shape.shapes, group or shape)
        else:
            yield shape, group


def _tag(shape) -> str:
    return shape._element.tag.rsplit("}", 1)[-1]


def _is_connector(shape) -> bool:
    return _tag(shape) == "cxnSp"


def _is_autoshape(shape) -> bool:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    return _tag(shape) == "sp" and shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE


def _chart_texts(chart) -> list[tuple[str, str]]:
    out = []
    try:
        if chart.has_title:
            out.append(("chart title", chart.chart_title.text_frame.text))
    except Exception:
        pass
    for plot in chart.plots:
        try:
            out += [("chart category", str(c)) for c in plot.categories]
        except Exception:
            pass
        for series in plot.series:
            out.append(("chart series", str(series.name or "")))
    return out


def _drawing_count(shapes_on_slide) -> tuple[int, int]:
    """(connectors, drawing autoshapes) of a slide: thin accent bars and monospace code panels not counted."""
    connectors = autoshapes = 0
    for shape, _ in shapes_on_slide:
        if _is_connector(shape):
            connectors += 1
        elif _is_autoshape(shape):
            if (shape.height or 0) < .1 * EMU_IN or (shape.width or 0) < .1 * EMU_IN:
                continue
            if shape.has_text_frame and _mono(shape.text_frame):
                continue
            autoshapes += 1
    return connectors, autoshapes


def _places(prs):
    """Every text-bearing place of the file: dicts {slide, what, text, frame?, shape?, drawing}."""
    for number, slide in enumerate(prs.slides, 1):
        on_slide = list(_walk(slide.shapes))
        connectors, autoshapes = _drawing_count(on_slide)
        drawing = connectors >= 2 or autoshapes >= 3
        for shape, group in on_slide:
            base = {"slide": number, "shape": shape, "drawing": drawing,
                    "grouped": group is not None, "name": shape.name}
            if _tag(shape) == "pic":
                c_nv = shape._element.xpath("./p:nvPicPr/p:cNvPr")[0]
                said = " ".join(c_nv.get(k) or "" for k in ("descr", "title", "name"))
                yield {**base, "what": "picture", "text": said}
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        yield {**base, "what": "table cell", "text": cell.text, "frame": cell.text_frame}
                continue
            if getattr(shape, "has_chart", False) and shape.has_chart:
                for what, text in _chart_texts(shape.chart):
                    yield {**base, "what": what, "text": text}
                continue
            if shape.has_text_frame and shape.text_frame.text:
                what = "connector" if _is_connector(shape) else "autoshape" if _is_autoshape(shape) else "textbox"
                yield {**base, "what": what, "text": shape.text_frame.text, "frame": shape.text_frame}
        if slide.has_notes_slide:
            yield {"slide": number, "what": "notes", "text": slide.notes_slide.notes_text_frame.text,
                   "drawing": False, "name": "notes"}


def _judge(kind: str, place: dict) -> str:
    what, text, frame = place["what"], place["text"], place.get("frame")
    if what == "notes":
        return "notes only"
    if what == "picture":
        return "picture"
    if what == "table cell":
        return "native" if kind in TABLE_KINDS | {"kpi"} else "plain text"
    if what.startswith("chart"):
        return "native" if kind in CHART_KINDS | {"kpi"} else "plain text"
    mono = frame is not None and _mono(frame)
    if kind in CODE_KINDS:
        return "native" if mono else "plain text"
    if mono or _has_source(text):
        return "code text"
    if kind in DIAGRAM_KINDS:
        return "native" if what in ("autoshape", "connector") or place["drawing"] or place["grouped"] else "plain text"
    if kind == "kpi":
        return "native" if what == "autoshape" else "plain text"
    if kind == "callout":
        return "native" if what == "autoshape" else "plain text"
    if kind == "webapp":   # the intended view: an 'AI가 만든 앱' card (an autoshape), never the page's code
        return "native" if what == "autoshape" else "plain text"
    if kind in PICTURE_KINDS:
        return "plain text"
    return "native"   # long_text_headings and other text kinds: a native text frame


def _run_marked(paragraph, marker: str) -> str | None:
    """'native' when the run with `marker` stands out from the paragraph's other runs, else 'plain text'."""
    from pptx.oxml.ns import qn

    def look(run):
        colour = None
        try:
            if run.font.color and run.font.color.type is not None:
                colour = str(run.font.color.rgb)
        except Exception:
            colour = None
        highlight = run._r.find(qn("a:rPr")) is not None and run._r.find(qn("a:rPr")).find(qn("a:highlight")) is not None
        return bool(run.font.bold), colour, highlight

    runs = [r for r in paragraph.runs if r.text]
    hit = [r for r in runs if marker in r.text]
    if not hit:
        return None
    bold, colour, highlight = look(hit[0])
    others = [look(r) for r in runs if r is not hit[0] and r.text.strip()]
    if highlight:
        return "native"
    if not others:
        return "native" if bold else "plain text"
    if bold and not all(o[0] for o in others):
        return "native"
    if colour and any(o[1] != colour for o in others):
        return "native"
    return "plain text"


def _keyword(places: list[dict], marker: str) -> tuple[str, list]:
    slide_places = [p for p in places if p["what"] != "notes"]
    where = [(p["slide"], p["what"]) for p in places if marker in p["text"]]
    if any("{{k:" in p["text"] for p in slide_places):
        return "code text", where
    best = None
    for p in slide_places:
        if marker in p["text"] and p.get("frame") is not None:
            for paragraph in p["frame"].paragraphs:
                got = _run_marked(paragraph, marker)
                if got and (best is None or RANK[got] < RANK[best]):
                    best = got
    if best:
        return best, where
    if any(marker in p["text"] for p in slide_places):
        return "plain text", where
    return ("notes only" if where else "missing"), where


def inventory(pptx_bytes: bytes, detail: bool = False) -> dict:
    """{kind_key: status} for every kind of KINDS (see the module's docstring for the statuses).
    detail=True: {kind_key: {"status", "where": [(slide, what, status)], "label", "marker"}}."""
    from pptx import Presentation

    prs = Presentation(io.BytesIO(pptx_bytes))
    places = list(_places(prs))
    out = {}
    for kind, label, marker in KINDS:
        if kind == "keyword_marks":
            status, where = _keyword(places, marker)
            out[kind] = {"status": status, "where": where, "label": label, "marker": marker}
            continue
        where = [(p["slide"], p["what"], _judge(kind, p)) for p in places if marker in p["text"]]
        status = min((w[2] for w in where), key=RANK.__getitem__, default="missing")
        out[kind] = {"status": status, "where": where, "label": label, "marker": marker}
    return out if detail else {k: v["status"] for k, v in out.items()}


def deck_facts(pptx_bytes: bytes) -> dict:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(pptx_bytes))
    return {"slides": len(prs.slides), "bytes": len(pptx_bytes)}
