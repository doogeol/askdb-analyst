"""The corpus of the auto-visuals work (docs/design-auto-visuals.md, docs/auto-visuals-audit.md).

About 45 realistic questions, each with what a WEAK model writes back: mostly prose, sometimes a Markdown table,
rarely a fence (and then often a broken one). `result` is what the SQL of the answer returned (None for a question
answered from documents or in 일반 대화). `expect[level]` lists the figure categories the planner must make for every
answer form at that level; `never` lists figure types that must not appear. The stand-in is an approximation of a
weak company model: it was written by hand from the owner's description, not recorded from the real model.
"""
from __future__ import annotations

F = "```"


def R(columns, rows, truncated=False):
    return {"columns": columns, "rows": rows, "truncated": False if not truncated else True}


def md_table(columns, rows):
    head = "| " + " | ".join(str(c) for c in columns) + " |"
    rule = "| " + " | ".join("---" for _ in columns) + " |"
    body = ["| " + " | ".join("" if v is None else (f"{v:,}" if isinstance(v, int) else str(v)) for v in row) + " |"
            for row in rows]
    return "\n".join([head, rule, *body])


def case(id, kind, q, result=None, prose=None, table=None, broken=None, auto=(), less=(), always=None, never=(),
         mode=None):
    return {"id": id, "kind": kind, "q": q, "mode": mode or ("data" if result is not None else "plain"),
            "result": result, "answers": {"prose": prose, "table": table, "broken": broken},
            "expect": {"auto": list(auto), "less": list(less), "always": list(always if always is not None else auto)},
            "never": list(never)}


MONTHS = R(["월", "매출"], [[f"2026-{m:02d}", v] for m, v in zip(range(1, 13),
           [1210, 1185, 1302, 1356, 1420, 1398, 1511, 1580, 1622, 1705, 1840, 2150])])
PRODUCTS = R(["제품", "판매량"], [["무선 이어폰", 4210], ["보조배터리", 3820], ["충전 케이블", 3555], ["스마트워치", 2980],
             ["블루투스 스피커", 2410], ["태블릿 거치대", 1980], ["노트북 파우치", 1720], ["USB 허브", 1530],
             ["마우스패드", 1210], ["키보드", 980]])
SHARE = R(["채널", "비중(%)"], [["온라인몰", 42.5], ["오프라인 매장", 27.3], ["홈쇼핑", 15.2], ["제휴몰", 10.0], ["기타", 5.0]])
QUARTERS = R(["분기", "매출", "비용"], [[f"{y}-Q{q}", 1000 + i * 85, 820 + i * 40]
             for i, (y, q) in enumerate([(y, q) for y in (2024, 2025) for q in (1, 2, 3, 4)])])
LONG = R(["분기", "지역", "매출"], [[f"2025-Q{q}", r, 300 + q * 20 + k * 55]
         for q in (1, 2, 3, 4) for k, r in enumerate(["서울", "부산", "대구", "광주"])])
BEFORE_AFTER = R(["구분", "평균 처리시간(분)"], [["도입 전", 42.0], ["도입 후", 18.5]])
AMOUNTS = R(["주문금액"], [[v] for v in [12000, 15500, 18000, 9900, 22000, 31000, 27500, 16000, 14200, 19800, 45000,
             38000, 21000, 17600, 13300, 28900, 33100, 11000, 24400, 26700, 19900, 15100, 42000, 18800, 20500, 16900,
             12800, 30200, 22800, 25500, 14700, 17200, 36500, 21900, 19300, 23600, 28100, 15800, 13900, 40100]])
SCATTER = R(["광고비", "매출"], [[a, s] for a, s in [(120, 1500), (80, 1100), (200, 2300), (150, 1750), (60, 900),
            (240, 2600), (90, 1250), (170, 1900), (130, 1640), (210, 2450), (110, 1380), (70, 1010)]])
KPI = R(["총매출", "주문수", "평균 객단가", "반품률(%)"], [[184200000, 6120, 30098, 2.4]])
ONE = R(["주문수"], [[6120]])
WIDE = R(["지점", "매출", "비용", "이익", "주문수", "고객수", "반품수"],
         [[f"{n}점", 900 - i * 60, 610 - i * 35, 290 - i * 25, 3100 - i * 180, 1800 - i * 90, 40 + i * 3]
          for i, n in enumerate(["강남", "잠실", "홍대", "분당", "일산", "수원", "인천", "부천"])])
SPARK = R(["제품", "1월", "2월", "3월", "4월", "5월", "6월"],
          [["무선 이어폰", 610, 640, 700, 690, 760, 810], ["보조배터리", 520, 500, 540, 600, 580, 620],
           ["충전 케이블", 480, 470, 450, 490, 510, 505], ["스마트워치", 300, 340, 390, 420, 470, 530]])
JOINS = R(["left_table", "left_column", "right_table", "right_column"],
          [["orders", "customer_id", "customers", "id"], ["order_items", "order_id", "orders", "id"],
           ["order_items", "product_id", "products", "id"], ["payments", "order_id", "orders", "id"]])
TOP = R(["고객사", "매출(만원)"], [[f"고객사 {chr(65 + i)}", 5200 - i * 170] for i in range(25)])
YEARS = R(["연도", "매출(억원)"], [[2025, 182], [2026, 214]])
PNL = R(["지점", "영업손익(만원)"], [["강남", 1250], ["잠실", 830], ["홍대", -210], ["분당", 410], ["일산", -95], ["수원", 120]])
VISITS = R(["일자", "방문자"], [["2026-11-0" + str(d), v] for d, v in zip(range(1, 10),
           [1320, 1288, None, 1410, 1502, 1490, None, 1610, 1655])])
PCT = R(["부서", "달성률"], [["영업1팀", "87%"], ["영업2팀", "104%"], ["영업3팀", "76%"], ["마케팅팀", "92%"]])
SECRET = R(["주민번호", "주문수"], [["900101-1******", 5], ["850505-2******", 3], ["771212-1******", 9]])
REGIONS = R(["시도", "매출(억원)"], [[n, v] for n, v in zip(
    ["서울", "경기", "부산", "인천", "대구", "대전", "광주", "울산", "세종", "강원", "충북", "충남", "전북", "전남", "경북",
     "경남", "제주"], [512, 430, 160, 120, 98, 75, 70, 66, 21, 40, 44, 58, 39, 41, 62, 88, 30])])
EVENTS = R(["날짜", "일정"], [["2026-01-12", "착수 회의"], ["2026-02-20", "요구사항 확정"], ["2026-04-01", "설계 완료"],
           ["2026-06-15", "1차 개발 완료"], ["2026-08-31", "오픈"]])

BROKEN_PIE = f"""{F}mermaid
pie title 비중
  "온라인몰" 42.5
  "오프라인" :
{F}"""

CASES = [
    # --- data questions (a SQL result exists; the weak model describes it in words) ---------------------------------
    case("monthly_sales", "trend", "2026년 월별 매출 추이를 알려줘", MONTHS,
         prose="2026년 매출은 1월 1,210만 원에서 12월 2,150만 원으로 꾸준히 늘었습니다. 2월에 잠깐 줄었다가 3월부터 "
               "계속 올랐고, 11~12월에 크게 뛰었습니다.",
         table="월별 매출입니다.\n\n" + md_table(MONTHS["columns"], MONTHS["rows"]) + "\n\n12월이 가장 높습니다.",
         broken="월별 매출입니다.\n\n" + F + "mermaid\nxychart-beta\n  x-axis [1월, 2월\n" + F,
         auto=["chart"], less=["chart"]),
    case("product_ranking", "ranking", "가장 많이 팔린 제품 순위 10개", PRODUCTS,
         prose="판매량 1위는 무선 이어폰(4,210개)이고 보조배터리, 충전 케이블이 뒤를 이었습니다.",
         table="| 순위 | 제품 | 판매량 |\n|---|---|---|\n" + "\n".join(f"| {i + 1} | {p} | {v:,} |"
                                                                for i, (p, v) in enumerate(PRODUCTS["rows"])),
         auto=["chart"], less=["chart"]),
    case("channel_share", "ratio", "판매 채널별 매출 비중은?", SHARE,
         prose="온라인몰이 42.5%로 가장 크고, 오프라인 매장 27.3%, 홈쇼핑 15.2% 순입니다.",
         table="채널별 비중입니다.\n\n" + md_table(SHARE["columns"], SHARE["rows"]),
         broken="비중입니다.\n\n" + BROKEN_PIE, auto=["chart"], less=["chart"]),
    case("quarter_two_measures", "trend", "분기별 매출과 비용 추이 비교", QUARTERS,
         prose="매출과 비용 모두 늘었지만 매출이 더 빠르게 늘어 격차가 커졌습니다.", auto=["chart"], less=["chart"]),
    case("region_quarter_long", "comparison", "지역별 분기 매출을 비교해줘", LONG,
         prose="모든 지역에서 분기마다 매출이 늘었고 광주가 가장 높습니다.", auto=["chart"]),
    case("before_after", "before_after", "새 시스템 도입 전후 처리시간 비교", BEFORE_AFTER,
         prose="도입 후 평균 처리시간이 42분에서 18.5분으로 줄었습니다.", auto=["chart"]),
    case("amount_distribution", "distribution", "주문금액 분포는 어때?", AMOUNTS,
         prose="주문금액은 대부분 1만~3만 원 사이에 몰려 있고 4만 원이 넘는 주문은 드뭅니다.", auto=["chart"]),
    case("ad_vs_sales", "correlation", "광고비와 매출의 관계를 봐줘", SCATTER,
         prose="광고비가 많은 지점일수록 매출도 높은 경향이 뚜렷합니다.", auto=["chart"]),
    case("kpi_summary", "kpi", "이번 달 핵심 지표 요약", KPI,
         prose="이번 달 총매출은 1억 8,420만 원, 주문 6,120건, 평균 객단가 30,098원, 반품률 2.4%입니다.",
         auto=["chart"]),
    case("single_value", "single", "이번 달 주문 수는?", ONE, prose="이번 달 주문은 6,120건입니다.",
         never=["line", "bar", "kpi", "flow", "donut"]),
    case("branch_metrics", "many_columns", "지점별 실적 전체 표로 보여줘", WIDE,
         prose="강남점이 매출과 이익 모두 가장 높습니다.", auto=["chart"], always=["chart", "table"]),
    case("product_months", "sparkline", "제품별 1~6월 판매 추이", SPARK,
         prose="무선 이어폰과 스마트워치가 꾸준히 늘었습니다.", auto=["table"]),
    case("table_joins", "er", "주문 관련 테이블들이 어떻게 연결돼?", JOINS,
         prose="orders 는 customers 와 연결되고, order_items 는 orders 와 products 를 잇습니다.", auto=["diagram"],
         less=["diagram"]),
    case("project_events", "timeline", "프로젝트 일정 정리해줘", EVENTS,
         prose="- 2026-01-12: 착수 회의\n- 2026-02-20: 요구사항 확정\n- 2026-04-01: 설계 완료\n"
               "- 2026-06-15: 1차 개발 완료\n- 2026-08-31: 오픈",
         auto=["timeline"]),
    case("top_customers", "ranking", "매출 상위 고객사 25곳", TOP,
         prose="상위 25개 고객사의 매출은 5,200만 원에서 1,120만 원까지 분포합니다.", auto=["chart"]),
    case("year_over_year", "before_after", "작년 대비 올해 매출", YEARS,
         prose="올해 매출은 214억 원으로 작년 182억 원보다 17.6% 늘었습니다.", auto=["chart"]),
    case("branch_pnl", "comparison", "지점별 영업손익", PNL,
         prose="홍대점과 일산점은 적자입니다.", auto=["chart"]),
    case("daily_visits_nulls", "trend", "11월 일별 방문자 추이", VISITS,
         prose="방문자는 대체로 늘었고 3일과 7일은 집계가 없습니다.", auto=["chart"]),
    case("dept_rate_text", "comparison", "부서별 목표 달성률", PCT,
         prose="영업2팀만 목표를 넘었습니다.", auto=["chart"]),
    case("secret_column", "sensitive", "고객별 주문 수", SECRET,
         prose="세 고객의 주문 수입니다.", never=["bar", "line", "donut"]),
    case("sales_by_region", "geographic", "시도별 매출", REGIONS,
         prose="서울과 경기가 전체의 절반 가까이를 차지합니다.", auto=["chart"]),

    # --- answers from documents or 일반 대화 (no SQL result) ----------------------------------------------------------
    case("refund_procedure", "procedure", "환불 처리 절차를 알려줘",
         prose="환불은 다음 순서로 처리합니다.\n\n1. 고객이 환불 요청서를 제출합니다.\n2. 상담원이 주문 내역을 확인합니다.\n"
               "3. 구매 후 7일이 지났는지 확인합니다.\n4. 결제 수단으로 금액을 돌려줍니다.\n5. 고객에게 완료 문자를 보냅니다.",
         table="| 단계 | 할 일 |\n|---|---|\n| 1 | 환불 요청서 제출 |\n| 2 | 주문 내역 확인 |\n| 3 | 7일 경과 여부 확인 |\n"
               "| 4 | 결제 수단으로 환불 |\n| 5 | 완료 문자 발송 |",
         broken="환불 절차입니다.\n\n" + F + "mermaid\nflowchart TD\n  A[요청서 제출] --> B[주문 확인\n  B --> C{7일 경과?}\n"
                + F + "\n\n1. 요청서 제출\n2. 주문 확인\n3. 7일 경과 확인\n4. 환불",
         auto=["flow"], less=["flow"]),
    case("ordinal_words", "procedure", "신규 입사자 계정 발급 순서",
         prose="첫째, 인사팀이 입사 정보를 등록합니다. 둘째, 전산팀이 사내 계정을 만듭니다. 셋째, 팀장이 권한을 승인합니다. "
               "넷째, 입사자가 첫 로그인 후 비밀번호를 바꿉니다.",
         auto=["flow"]),
    case("approval_branch", "decision_tree", "구매 결재는 어떻게 진행돼?",
         prose="1. 요청자가 구매 요청을 올립니다.\n2. 금액이 100만 원 이상인가요? 이상이면 본부장 승인, 아니면 팀장 승인입니다.\n"
               "3. 구매팀이 발주합니다.\n4. 물품을 받고 검수합니다.",
         auto=["flow"]),
    case("paragraph_steps", "procedure", "엑셀 파일을 올려서 분석하는 방법",
         prose="먼저 왼쪽 메뉴에서 파일 추가를 누릅니다. 그다음 엑셀 파일을 고르고 시트를 확인합니다. 다음으로 동기화를 눌러 "
               "표를 만듭니다. 마지막으로 질문 창에 궁금한 점을 적습니다.",
         auto=["flow"]),
    case("data_pipeline", "pipeline", "데이터 파이프라인 구조 설명",
         prose="데이터는 수집 → 정제 → 적재 → 집계 → 보고서 순서로 흐릅니다. 매일 새벽 2시에 한 번 돕니다.",
         auto=["flow"]),
    case("system_architecture", "architecture", "주문 시스템 아키텍처를 설명해줘",
         prose="주문 시스템은 다음으로 구성됩니다.\n\n- 화면\n  - 고객 웹\n  - 관리자 화면\n- 서버\n  - 주문 API\n  - 결제 모듈\n"
               "- 저장소\n  - 주문 DB\n  - 로그 저장소",
         auto=["diagram"]),
    case("org_chart", "org", "우리 본부 조직 구조",
         prose="## 조직 구성\n\n- 영업본부\n  - 영업1팀\n  - 영업2팀\n  - 영업지원팀\n- 기술본부\n  - 개발팀\n  - 품질팀",
         auto=["diagram"]),
    case("login_sequence", "sequence", "로그인할 때 시스템끼리 어떤 호출을 해?",
         prose="사용자가 웹 서버에 로그인 요청을 보냅니다. 웹 서버가 인증 서버에 토큰 발급을 요청합니다. 인증 서버가 웹 서버에 "
               "토큰을 반환합니다. 웹 서버가 사용자에게 로그인 결과를 응답합니다.",
         auto=["diagram"]),
    case("device_arrows", "sequence", "READ 명령의 순서",
         prose="호스트와 장치는 이렇게 주고받습니다.\n\n호스트 -> 장치: READ 명령\n장치 -> 호스트: 데이터\n호스트 -> 장치: ACK",
         broken="순서입니다.\n\n" + F + "mermaid\nsequenceDiagram\n  호스트->>장치 READ 명령\n  장치-->>호스트: 데이터\n  end\n" + F,
         auto=["diagram"]),
    case("order_states", "state_machine", "주문 상태는 어떻게 바뀌어?",
         prose="주문 상태는 접수에서 결제완료로 바뀝니다. 결제완료에서 배송중으로 바뀝니다. 배송중에서 배송완료로 바뀝니다. "
               "결제완료에서 취소로 바뀔 수도 있습니다.",
         auto=["diagram"]),
    case("project_schedule", "timeline", "내년 프로젝트 일정",
         prose="- 2027년 1월: 착수\n- 2027년 3월: 설계 완료\n- 2027년 6월: 개발 완료\n- 2027년 8월: 시범 운영\n"
               "- 2027년 10월: 정식 오픈",
         table="| 시기 | 일정 |\n|---|---|\n| 2027년 1월 | 착수 |\n| 2027년 3월 | 설계 완료 |\n| 2027년 6월 | 개발 완료 |\n"
               "| 2027년 10월 | 정식 오픈 |",
         auto=["timeline"]),
    case("quarter_milestones", "timeline", "분기별 목표",
         prose="Q1: 신규 고객 20곳 확보\nQ2: 재계약률 90% 달성\nQ3: 해외 시범 판매\nQ4: 연 매출 200억 달성",
         auto=["timeline"]),
    case("cause_effect", "cause_effect", "결제 실패가 늘어난 원인은?",
         prose="서버 과부하로 인해 응답 지연이 생겼습니다. 응답 지연 때문에 결제 시간 초과가 늘었습니다. "
               "결제 시간 초과 때문에 결제 실패가 늘었습니다.",
         auto=["flow"]),
    case("fk_prose", "er", "테이블 관계를 설명해줘",
         prose="orders.customer_id → customers.id 로 연결되고, order_items.order_id → orders.id, "
               "order_items.product_id → products.id 입니다.",
         auto=["diagram"]),
    case("compare_options", "comparison", "온프레미스와 클라우드 방식 비교",
         prose="### 온프레미스\n- 비용: 초기 비용 큼\n- 확장성: 낮음\n- 보안 통제: 직접\n\n### 클라우드\n- 비용: 쓴 만큼\n"
               "- 확장성: 높음\n- 보안 통제: 공동 책임",
         auto=["table"]),
    case("label_number_list", "list_numbers", "지역별 접수 건수",
         prose="지역별 접수 건수는 다음과 같습니다.\n\n- 서울: 120건\n- 부산: 85건\n- 대구: 60건\n- 광주: 40건\n- 대전: 35건",
         auto=["chart"]),
    case("plain_numeric_table", "md_table", "지난 6개월 방문자 수 정리",
         prose="방문자 수입니다.\n\n" + md_table(["월", "방문자"], [["6월", 1520], ["7월", 1610], ["8월", 1580], ["9월", 1720],
                                                                ["10월", 1850], ["11월", 1930]]),
         auto=["chart"], less=["chart"]),
    case("english_steps", "procedure", "How do I export a report?",
         prose="To export a report:\n\n1. Open the answer.\n2. Press Export.\n3. Choose PDF or PowerPoint.\n4. Save the file.",
         auto=["flow"]),
    case("one_sentence", "trivial", "이 기능 쓸 수 있어?", prose="네, 지금 바로 쓸 수 있습니다.",
         never=["flow", "tree", "sequence", "line", "bar", "timeline", "state", "er", "kpi"]),
    case("good_model_fence", "model_fence", "배포 흐름을 그려줘",
         prose="배포 흐름입니다.\n\n" + F + "diagram\nbuild: 빌드\ntest: 시험\ndeploy: 배포 #강조\nbuild -> test -> deploy\n"
               + F + "\n\n1. 빌드\n2. 시험\n3. 배포",
         never=["flow"]),
    case("broken_sequence", "model_fence", "API 호출 순서를 그려줘",
         prose="호출 순서입니다.\n\n" + F + "mermaid\nsequenceDiagram\n  클라이언트->>서버 요청\n  서버->>DB: 조회\n"
               "  DB-->>서버: 결과\n  end\n" + F,
         auto=["diagram"]),
    case("upload_howto_long", "procedure", "사내 문서 서버에 자료 올리는 절차 자세히",
         prose="자료를 올리는 절차는 다음과 같습니다.\n\n1단계: 올릴 파일의 보안 등급을 확인합니다.\n2단계: 문서 서버에 로그인합니다.\n"
               "3단계: 부서 폴더를 엽니다.\n4단계: 파일을 끌어다 놓습니다.\n5단계: 공유 대상을 고릅니다.\n6단계: 결재를 요청합니다.",
         auto=["flow"], less=["flow"]),
    case("component_hierarchy", "hierarchy", "앱의 구성 요소",
         prose="## 구성\n\n- 프론트엔드\n  - 화면\n  - 상태 관리\n- 백엔드\n  - API\n  - 배치 작업\n- 데이터\n  - 웨어하우스",
         auto=["diagram"]),
    case("mindmap_ideas", "mindmap", "신제품 아이디어를 마인드맵으로 정리해줘",
         prose="- 신제품 아이디어\n  - 기능\n    - 음성 명령\n    - 자동 정리\n  - 대상\n    - 학생\n    - 직장인\n"
               "  - 가격\n    - 구독형",
         auto=["mindmap"]),
    case("stages_numbered", "pipeline", "모델 학습 파이프라인 단계",
         prose="1. 데이터 수집\n2. 전처리\n3. 학습\n4. 평가\n5. 배포", auto=["flow"], less=["flow"]),
]
