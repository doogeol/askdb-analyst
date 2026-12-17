"""The 14 drawings of the layout-gate corpus (design-layout-qa.md section 8): real-looking diagrams that used to
show the defects D1-D11 (crossing trees, a wide fan-out, parallel lines 8 px apart, two self loops on one box, ER
cardinality on the border, ...). `lang_of(name)` is the fence language of each. Used by test_layout_qa_repair.py."""
K = "고객관리시스템의주문접수처리및재고확인을위한매우긴단계이름입니다"
CORPUS = {
 "flow_td_branch_loop": """flowchart TD
A[주문 접수] --> B{재고 있음?}
B -->|예| C[결제 요청]
B -->|아니오| D[입고 대기 및 공급업체에 재주문 요청]
D --> B
C --> E{결제 성공?}
E -->|성공| F[배송 준비]
E -->|실패| G[고객에게 실패 알림 문자 발송]
G --> C
F --> H((완료))""",
 "flow_lr_long_korean": f"""flowchart LR
A[{K}] --> B[짧음]
B --> C[{K[:20]} 확인 단계]
C -->|매우 긴 라벨이 붙은 화살표입니다 정말로 깁니다| D[끝]
A --> D""",
 "flow_many_nodes": "flowchart TD\n" + "\n".join(
     f"N{i}[단계 {i}] --> N{j}[단계 {j}]" for i in range(30) for j in (i * 2 + 1, i * 2 + 2) if j < 40),
 "flow_cross_heavy": "flowchart TD\n" + "\n".join(
     f"A{i}[원천 {i}] --> B{j}[대상 {j}]" for i in range(6) for j in range(6) if (i + j) % 2 == 0),
 "flow_subgraphs": """flowchart TB
subgraph 프론트엔드
  W[웹 화면] --> M[모바일 앱]
end
subgraph 백엔드 서비스 영역
  G[API 게이트웨이] --> S1[주문 서비스]
  G --> S2[결제 서비스]
  S1 --> DB[(주문 DB)]
  S2 --> DB
end
W --> G
M --> G
S2 --> X[외부 PG사]""",
 "flow_back_edges": """flowchart TD
A[시작] --> B[검토]
B --> C[수정]
C --> D[재검토]
D --> E[승인]
E --> F[배포]
D -->|반려| B
F -->|롤백| C
E -->|다시| A""",
 "flow_self_loop": """flowchart LR
A[대기] --> B[처리 중]
B --> B
B -->|재시도| B
B --> C[완료]""",
 "flow_wide_fanout": "flowchart TD\nR[중앙 허브]\n" + "\n".join(f"R --> C{i}[하위 시스템 {i} 연동 모듈]" for i in range(14)),
 "sequence": """sequenceDiagram
participant U as 사용자
participant W as 웹 서버(인증 포함)
participant D as 데이터베이스
U->>W: 로그인 요청 (아이디와 비밀번호를 담은 매우 긴 메시지)
activate W
W->>D: 사용자 조회
D-->>W: 결과
W-->>U: 토큰 발급
deactivate W
Note over U,D: 모든 통신은 암호화된다
U->>U: 자기 자신에게""",
 "state": """stateDiagram-v2
[*] --> 대기
대기 --> 처리중 : 요청 도착
처리중 --> 완료 : 성공
처리중 --> 실패 : 오류
실패 --> 대기 : 재시도
완료 --> [*]""",
 "er": """erDiagram
CUSTOMER ||--o{ ORDER : places
ORDER ||--|{ LINE_ITEM : contains
PRODUCT ||--o{ LINE_ITEM : "ordered in"
CUSTOMER {
  string id
  string name
}""",
 "timeline": """timeline
title 프로젝트 일정
2024 1분기 : 기획 : 요구사항 정리
2024 2분기 : 설계 : 아키텍처 검토와 매우 긴 설명이 붙은 단계
2024 3분기 : 개발
2024 4분기 : 출시 : 안정화""",
 "box_spec_groups": """제목: 데이터 흐름
[수집]
src: 원천 시스템 #blue
api: 외부 API 연동 서버 @외부
[처리]
etl: ETL 변환 작업 @처리
q: 메시지 큐 @데이터
[저장]
dw: 데이터 웨어하우스 @데이터
src -> etl : 매일 밤
api -> q
q -> etl
etl -> dw : 적재
dw ~> src : 피드백""",
 "box_spec_plain": """a: 시작
b: 검증 단계
c: 처리
d: 종료
a -> b -> c -> d
b -> d : 건너뜀
c -> a : 재시작""",
}


def lang_of(name: str) -> str:
    return "diagram" if name.startswith("box_") else "mermaid"
