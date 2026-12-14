# askdb 설계: 질문·답 보강(A1~A5)과 대시보드·예약 보고서(B6~B7)

대상 코드: `wiki-blocks` 브랜치(읽기만 함). 제품 코드는 이 문서에 없다. 경로는 모두 `askdb/` 기준.
"확인 필요"라고 적은 곳은 코드를 끝까지 읽지 않았거나 실행해 보지 않은 부분이다.

## 0. 이미 있는 것 (재사용 대상)

| 영역 | 있는 것 | 위치 |
|---|---|---|
| 근거 | 답마다 번호 붙은 근거 `entry.evidence`(doc/sql/ref), 준 문서 `entry.sources`, 최종 `entry.sql`, 중간 조회 `entry.queries`, 결과 표 `entry.result`. 화면: 답 아래 "근거" 구역, "계산 방법" 패널 | `cite.py`, `static/cite.js`, `static/ask.js`(fillHow) |
| 평가(시험) | `evals.yml` 문항(sql/text/clarify/manual), 저장(sha 확인), 채점, 실행 기록. 화면: 기준 > 답변 평가 | `evals.py`, `web_evals.py`, `static/evals.js` |
| 정의 검수 | `overrides.yml` 한 줄 수정(조인·지표 확정) | `review.py` |
| 위키 | 사람이 쓴 페이지 생성·수정, 동기화 때 `docs.chunks`에 실려 답의 검색 대상이 됨. 비밀값 가림 `ingest.redact` | `wiki.py`, `wiki_fs.py`(new_note, create) |
| 내보내기 | 결과 표 xlsx, 대화 전체 xlsx/md, 답→슬라이드 미리보기와 `.pptx`("슬라이드로"), "이 답 인쇄"(window.print), 답마다 단독 HTML 보고서 파일 | `xlsx.py`, `slides.py`, `chart.py`(write_report), `web.py` 라우트 |
| 차트 | 서버 `chart_spec`(bar/line, 계열 8개), 화면 `static/chart.js`, pptx 네이티브 차트 | `chart.py`, `slides.py` |
| 스케줄러 | 서버에 시계 하나(60초마다 `autosync.tick`): 자동 동기화, 자동 백업, 저장소 폴링. 사람이 질문하면 양보 | `web.py`(run_scheduler), `autosync.py` |
| 대화 | 대화 저장·검색, "다시 질문"(입력창에 채움) | `chats.py`, `static/ask.js` |
| 읽기 전용 SQL | `db.run_query`: SELECT 한 문장, read_only 연결, 외부 접근 잠금, 30초 제한 | `db.py` |

없는 것: 답이 쓴 **표 목록**, 답을 만든 시점의 **자료 기준 시각**, 정정, 저장한 질문, 후속 질문 제안, 답 하나의 xlsx, 서버가 만드는 PDF, 대시보드, 예약 보고서, 알림.

## 1. 공통 결정

- 새 폴더 `<project>/boards/`: `saved.json`, `corrections.jsonl`, `dashboard.json`, `reports.json`. 쓰기는 `chats.py`의 `_write_json`과 같은 방식(임시 파일 후 교체, 0600). `backup.TOP_DIRS`에 `"boards"` 한 단어 추가(백업·복원 대상).
- 실행 상태와 캐시는 `local/`(기존 관례: 내보내기에 안 들어감): `local/reports.json`, `local/board-cache/<card>.json`.
- 보고서 산출물은 `artifacts/reports/`(기존 관례: 요청할 때만 백업).
- SQL을 다시 돌리는 길은 `db.run_query` 하나뿐. 새 실행 경로를 만들지 않는다.
- 답·카드·보고서는 모두 `synced_at`(웨어하우스 기준 시각, `web.warehouse_state`)을 같이 저장하고 화면에 "자료 기준 12-13 09:00"으로 보인다.
- 모델이 낸 글(후속 질문, 차트 제목 등)은 데이터다: `textContent`로만 그리고, 길이를 자르고, 제어문자를 지운다.
- 새 화면 코드는 새 모듈로(`static/basis.js`, `saved.js`, `board.js`, `reports.js`; `web_saved.py`, `web_board.py`, `web_reports.py`). `ask.js`와 `web.py`는 호출 한두 줄만 건드린다. 지금 다른 작업이 고치는 `static/wiki.js`, `static/wikitext.js`는 건드리지 않는다.
- 새 의존성 없음. 예외 후보는 PDF뿐(5절, 질문 Q3).

## 2. 항목별 설계

### A1. 근거 보기 (작음: 파이썬 ~80, JS ~150, 테스트 ~80줄)

지금: 문서 근거와 SQL은 이미 보인다. 표 목록과 기준 시각만 없고, 세 가지가 서로 다른 곳에 있다.

- 화면: 답 아래 버튼 "계산 방법"을 **"근거"**로 바꾸고 패널 하나에 세 구역을 둔다.
  - "표": 표 이름(친근한 이름), 어느 자료에서 왔는지, 행 수. 맨 위에 "자료 기준 2026-12-13 09:00".
  - "문서": 기존 `citeView.section(entry)` 그대로.
  - "SQL": 최종 SQL, 접힌 "중간 조회 N개", "SQL 탭에서 열기"(기존 `sql.load`).
  - 표 정보가 없는 옛 답: "이 답은 표 정보를 기록하기 전에 만든 답입니다."
- 데이터: 새 답 훅 `basis.hook`(기존 `answer_hooks`에 추가)이 entry에 `basis: {synced_at, tables: [{schema, table, source, rows}]}`를 넣는다.
  표 찾기: 웨어하우스 카탈로그의 `schema.table` 이름을 최종 SQL의 토큰과 맞춘다(따옴표 제거 후 비교). DuckDB의 `get_table_names`가 이 버전에 있으면 그것을 먼저 쓴다(확인 필요). 못 찾으면 빈 목록이고 답은 그대로 간다(훅 실패는 답을 잃지 않는다: 기존 동작).
- 라우트: 없음(entry에 실려 온다).
- 안전: 표 이름은 카탈로그에 있는 것만 싣는다(모델이 쓴 문자열을 그대로 믿지 않음).
- 테스트: 훅 단위(조인·CTE·따옴표·없는 표), 옛 entry 화면, 정적 검사(`test_static.py`).

### A4. 후속 질문 제안 (작음: 파이썬 ~50, JS ~60, 테스트 ~60줄)

지금: 없음.

- 방법: 추가 AI 호출 없이 `report` 도구에 선택 인자 `followups`(글 3개까지, 각 80자)를 더한다. 고칠 곳: `agent.REPORT_TOOL`, `agent.finish`, `Answer.followups`, `mcp_server.report`, `textmode.py`의 예시, `web.make_entry`.
- 화면: **마지막 답** 아래 "이어서 물어보기" 칩 3개까지. 누르면 그 글이 바로 질문으로 간다(칩에 전체 글이 보인다). 되묻는 답(clarification)과 오류에는 없다.
- 설정: `cite`와 같은 방식의 켜고 끄기(`followups`, 기본 켬).
- 안전: 문서 속 지시문이 제안에 섞일 수 있다. 글은 텍스트로만 그리고, 보내는 것은 사람이 누를 때뿐이며, 보낸 뒤에도 읽기 전용 SQL 안에서만 움직인다. 평가 채점은 `followups`를 보지 않는다.
- 테스트: finish의 자르기·형식 오류 무시, 텍스트 모드 파싱, 칩이 마지막 답에만 있는지.

### A3. 질문 저장과 한 번에 다시 실행 (작음: 파이썬 ~120, JS ~160, 테스트 ~90줄)

지금: "다시 질문"은 입력창에 채워 주기만 한다. 저장 목록은 없다.

- 화면: 질문 메뉴에 "질문 저장"(별). 대화 화면 입력창 위에 "저장한 질문" 목록(이름, 마지막 실행 시각). 항목을 누르면 **새 대화**에서 바로 실행(앞 대화의 영향을 받지 않도록). 항목 메뉴: "이름 바꾸기", "삭제".
- 데이터: `boards/saved.json` = `{version, items: [{id, title, question, created, last_run, runs}]}`, 100개까지, 질문 4000자(기존 한도).
- 라우트(`web_saved.py`): `GET/POST {base}/saved`, `PATCH/DELETE {base}/saved/{sid}`, `POST {base}/saved/{sid}/ran`. 실행 자체는 화면이 기존 `POST chats` + `POST chats/{cid}/ask`를 부른다(새 실행 경로 없음).
- 안전: 저장되는 것은 사람이 친 질문뿐. 답은 매번 새로 만들므로 옛 숫자가 남지 않는다.
- 테스트: CRUD, 한도, 동시 수정(기존 `hub.edit`), 백업에 `boards/`가 들어가는지.

### A2. 정정 (중간: 파이썬 ~220, JS ~200, 테스트 ~160줄)

지금: 평가 문항 편집기와 위키 편집기는 따로 있다. 답에서 바로 가는 길이 없다.

- 화면: 답 아래 "정정" 버튼 → 대화상자.
  - "무엇이 틀렸나요?"(필수, 2000자)
  - "올바른 기준 또는 답"(필수, 4000자)
  - "올바른 SQL (선택)": 답의 SQL로 미리 채움. 넣으면 저장 전에 실행해 본다(`db.run_query`).
  - 체크 "위키에 기록"(기본 켬), "평가 문항에 추가"(기본 켬)
  - 저장 뒤 안내: "다음 동기화부터 답에 반영됩니다." + "지금 동기화". 정정한 답에는 "정정함" 표시와 위키 페이지·문항 링크.
- 위키: `wiki/정정/` 폴더에 정정 하나당 페이지 하나(`wiki_fs.create` 재사용). 내용은 질문, 틀린 점, 올바른 기준, SQL(코드 블록), 날짜. `status: reviewed`(사람이 쓴 글). 본문은 `ingest.redact`를 거친다.
- 평가: `evals.load_cases` + `save_cases`(sha 확인, `hub.edit` 안에서)로 문항 하나 추가. SQL이 있으면 `kind: sql`/`gold_sql`, 없으면 `kind: manual`/`reference`. 태그 `정정`. 200개 한도에 닿으면 위키만 쓰고 그 사실을 알린다.
- 색인: `boards/corrections.jsonl` 한 줄 = `{id, chat, entry, at, page, case}`. 대화 파일은 고치지 않는다.
- 라우트(`web_corrections.py` 또는 `web_saved.py`에 함께): `POST {base}/corrections`(body: chat, entry, wrong, right, sql?, wiki, eval), `GET {base}/corrections`.
- 솔직하게 적을 점:
  - 위키는 **동기화(전체 빌드)를 해야** 답에 실린다(`model.plan_append`가 위키 변경을 전체 빌드로 보낸다).
  - 반영은 검색 기반이라 **보장이 아니다**. 비슷한 질문에서 그 페이지가 검색돼야 한다. 고쳐졌는지 확인하는 수단이 평가 문항이다.
- 안전: 위키에는 **사람이 쓴 글만** 넣는다(틀린 답의 본문은 복사하지 않음: 모델이 쓴 글이 다시 근거가 되는 고리를 막는다). 올바른 SQL도 SELECT 한 문장만 통과.
- 테스트: 위키 페이지 내용·가림, 문항 종류 선택, sha 충돌, 한도, SQL 거부, 색인.

### A5. 엑셀·파워포인트·PDF로 내보내기 (작음~중간: 파이썬 ~60, JS ~80, CSS ~60, 테스트 ~60줄)

지금: 결과 표 xlsx, 대화 전체 xlsx, 답의 pptx, 인쇄가 **이미 된다**. 흩어져 있고, 답 하나의 xlsx와 PDF 파일이 없다.

- 화면: 답 아래 "내보내기" 메뉴 하나.
  - "엑셀 (.xlsx)": 답·표·SQL·근거 시트. 새 라우트 `GET .../entries/{eid}/answer.xlsx` = `xlsx.chat_file([entry])`(기존 함수).
  - "파워포인트 (.pptx)": 기존 `deck.pptx?block=auto`.
  - "PDF로 저장": 기존 인쇄를 부르고 "인쇄 창에서 'PDF로 저장'을 고르세요" 안내. 인쇄 스타일에 차트·표·근거·자료 기준 시각이 들어가도록 보강(현재 인쇄 스타일의 범위는 확인 필요).
- PDF 파일을 서버가 직접 만드는 길은 없다(Q3).
- 안전: xlsx는 기존대로 모든 글을 `write_string`으로(수식 주입 차단), pptx는 기존 `_clean`.
- 테스트: 라우트(xlsx 없음 처리 `needs_xlsx`), 메뉴 정적 검사, 인쇄 표시 속성.

### B6. 대시보드 (큼: 파이썬 ~300, JS ~380, CSS ~120, 테스트 ~220줄)

지금: 없음. 차트 그리기, 읽기 전용 실행, xlsx·pptx 만들기는 그대로 쓴다.

- 화면: 왼쪽 메뉴(대화 아래, 두 번째 자리)에 "대시보드". 답의 표·차트 옆 "대시보드에 고정". 카드: 제목, 차트/표/숫자 하나(결과가 1행이면 "숫자" 선택 가능), "자료 기준 … · 계산 …", 메뉴("이름 바꾸기", "넓게/좁게", "원래 답 열기", "떼기"). 위: "새로 고침", "내보내기"(엑셀·파워포인트·PDF로 저장). 빈 상태: "답의 차트에서 '대시보드에 고정'을 누르면 여기에 모입니다."
- 데이터: `boards/dashboard.json` = `{version, cards: [{id, title, view: chart|table|number, sql, chart, w: 1|2, from: {chat, entry}, question, created}]}`, 24장까지(순서 = 배열 순서). 결과 캐시 `local/board-cache/<id>.json` = `{ran_at, synced_at, ok, error, result(500행까지)}`.
- 새로 고침: 화면을 열 때 웨어하우스의 `synced_at`이 캐시보다 새 카드만 차례로 다시 계산(`db.run_query`, AI 호출 없음, 작업 스레드). 동기화 중이면 기다렸다가 한다.
- 실패한 카드(동기화 뒤 컬럼이 사라진 경우 등): **옛 숫자를 보이지 않고** "지금 자료로는 이 조회를 할 수 없습니다"와 "원래 답 열기".
- 라우트(`web_board.py`): `GET {base}/board`, `POST {base}/board/cards`(body: chat, entry, view, title), `PATCH/DELETE {base}/board/cards/{id}`, `PUT {base}/board/order`, `POST {base}/board/refresh`, `GET {base}/board/export.xlsx|.pptx`.
- 안전:
  - 고정할 때 SQL과 차트 정의는 **서버가 저장된 답에서 읽는다**(요청 본문의 SQL을 받지 않음).
  - CSP: 카드 너비는 클래스(`w1`/`w2`)로, 차트는 기존 SVG 그리기로. 인라인 스타일 없음.
  - 카드 제목은 모델이 쓴 차트 제목에서 올 수 있다: 80자, 텍스트로만.
- 내보내기: xlsx는 카드마다 시트 하나(`xlsx._Book`), pptx는 카드마다 한 장(`slides`의 Deck 모델을 만들어 `to_pptx`). 표지에 자료 기준 시각.
- 테스트: 고정(없는 답·SQL 없는 답 거부), 새로 고침 조건, 실패 카드, 한도, 순서, 내보내기 두 형식, 정적 검사.

### B7. 예약 보고서와 알림 (큼: 파이썬 ~320, JS ~220, 테스트 ~220줄)

지금: 시계와 "예정 시각 지나면 실행, 사람에게 양보" 구조가 있다(`autosync`). 보고서와 알림은 없다.

- 보고서의 정의(v1): **대시보드 카드의 SQL을 그 시각에 다시 돌린 것**. AI를 부르지 않으므로 아무도 안 보는 시간에 지어낸 숫자가 들어갈 수 없다. (AI 요약은 Q5.)
- 화면: 대시보드 위 "예약 보고서" → 목록과 편집: "이름", "주기"(매일/매주 + 요일), "시각", "카드"(전체/고르기), "형식"(HTML·엑셀·파워포인트), "일시 중지". 아래에 최근 결과 30개(시각, 자료 기준, 파일 받기, 실패 사유).
  고정 문구: **"askdb가 켜져 있을 때만 만들어집니다. 꺼져 있던 동안의 보고서는 다시 켠 뒤 가장 최근 것 한 번만 만듭니다."**
- 데이터: `boards/reports.json` = `{items: [{id, title, every: daily|weekly, weekday, at, cards: "all"|[ids], formats, paused}]}`, 10개까지. 상태 `local/reports.json` = `{<id>: {next, unseen, history: [{due, at, late, result, reason, synced_at, files}]}}`.
  산출물 `artifacts/reports/<id>/<YYYYMMDD-HHMM>/report.html|.xlsx|.pptx`, 보고서마다 최근 30회만 보관.
- 실행: `autosync.tick`에서 `reports.tick(ctx, found)` 호출(기존 `repo_watch.tick`과 같은 자리, 실패해도 다른 일은 계속). 조건: `next <= now`, 동기화 중 아님. 끝나면 `next`를 다음 시각으로.
  늦은 실행은 `late: true`와 "예정 09:00, 실제 13:20"으로 기록.
- 자료가 오래됐을 때: 보고서 머리에 자료 기준 시각을 크게 쓰고, 주기보다 오래됐으면 "자료가 N일 전 것입니다"를 넣는다. 자동 동기화와 묶지는 않는다. 편집 화면에 "자동 동기화를 보고서 시각보다 앞에 두세요" 안내만.
- HTML 보고서: `chart.write_report`의 틀(CSP `default-src 'none'`, chart.js 내장, 외부 요청 없음)을 여러 구역용으로 일반화. 모든 값은 `html.escape`.
- 알림(v1): 앱 안에서만. `/api/status`의 프로젝트 요약에 `reports_unseen`을 더해 메뉴 "대시보드"에 숫자 배지, 화면이 열려 있으면 토스트 "보고서 '주간 매출'을 만들었습니다". 실패도 같은 방식으로 알린다. 목록을 열면 읽음 처리.
  **창이 닫혀 있으면 알림은 뜨지 않는다**(다음에 열 때 배지로 보인다). 그 이상은 Q4.
- 라우트(`web_reports.py`): `GET/POST {base}/reports`, `PATCH/DELETE {base}/reports/{rid}`, `POST {base}/reports/{rid}/run`("지금 만들기"), `POST {base}/reports/{rid}/seen`, `GET {base}/reports/{rid}/runs/{stamp}/{file}`(첨부로 내려줌. file은 세 이름만 허용, stamp는 정규식 확인).
- 안전: 보고서 파일에는 실제 데이터가 있다 → 0600, 백업·내보내기 기본 제외(기존 `artifacts` 규칙), 토큰·주소·경로는 넣지 않는다. 알림 글에는 제목만(숫자 없음).
- 테스트: 다음 시각 계산(매일·매주·자정 넘김), 꺼져 있다 켠 경우 한 번만, 동기화 중 미룸, 실패 기록, 보관 30회, 파일 라우트의 경로 탈출 거부, 배지 수.

## 3. 구현 순서 (각 단계는 따로 커밋 가능, 앞 단계 없이도 동작)

1. **A1 근거**: `basis.hook` + "근거" 패널. (뒤 단계가 쓰는 `synced_at` 기록이 여기서 생긴다.)
2. **A4 후속 질문**: report 인자 + 칩.
3. **A3 질문 저장**: `boards/` 폴더와 백업 한 줄이 여기서 생긴다.
4. **A2 정정**: 위키 페이지 + 평가 문항 + 색인.
5. **A5 내보내기 메뉴**: answer.xlsx 라우트, 인쇄 스타일.
6. **B6-1 대시보드**: 고정, 보기, 새로 고침.
7. **B6-2 대시보드 내보내기**: xlsx, pptx, 여러 구역 HTML(7단계의 HTML을 8단계가 쓴다).
8. **B7 예약 보고서 + 앱 안 알림**.
9. (선택, 승인 뒤) Q3·Q4·Q5에서 고른 것.

1~5는 서로 순서를 바꿔도 된다(3과 4만 `boards/`를 공유: 먼저 하는 쪽이 만든다). 8은 6·7이 있어야 한다.
합계 어림: 파이썬 ~1,150줄, JS/CSS ~1,430줄, 테스트 ~890줄.

## 4. 소유자 질문 (괄호 안이 권장 기본값)

- Q1. "계산 방법" 버튼을 "근거"로 바꿔 한 패널로 합칠까, 버튼을 둘 다 둘까? (**합친다**)
- Q2. 정정을 `overrides.yml`의 규칙(rules)에도 넣을까? 규칙은 모든 질문에 항상 실려 효과가 확실하지만 질문마다 프롬프트가 길어진다. (**넣지 않는다. 위키 + 평가 문항만**)
- Q3. PDF: (a) 인쇄 창의 "PDF로 저장"만, (b) 설치된 Edge/Chrome을 창 없이 띄워 PDF 파일을 만든다(의존성은 없지만 브라우저 프로세스를 띄우므로 회사 PC 검증 필요), (c) PDF 라이브러리 추가(새 의존성 + 한글 글꼴 포함 문제). (**(a). 예약 보고서는 HTML·엑셀·파워포인트**)
- Q4. 창이 닫혀 있을 때의 알림: (a) 없음, 다음에 열 때 배지, (b) 창이 열려 있는 동안 브라우저 알림(권한 한 번 허용), (c) 보고서를 지정한 폴더(공유 드라이브 등)에도 복사, (d) 메일·메신저 전송(외부 요청 금지 원칙을 깨므로 별도 설계). (**(a)로 출시, (c)를 9단계 후보**)
- Q5. 예약 보고서에 AI가 쓴 요약 문단을 넣을까? 넣으면 무인 실행에서 AI를 부르고(회사 LLM 사용량, 질문 슬롯 점유), 글이 틀릴 수 있다. (**v1에서는 넣지 않는다. 숫자는 SQL로만**)
- Q6. PC가 꺼져 있던 동안 놓친 보고서: 켠 뒤 가장 최근 것 한 번만 만든다. PC 로그인 때 askdb를 자동으로 시작하게 할까? (**한 번만 만든다. 자동 시작은 이번 범위 밖**)
- Q7. 후속 질문 칩을 누르면 바로 보낼까, 입력창에 채우기만 할까? (**바로 보낸다**)
- Q8. 저장한 질문을 누르면 새 대화에서 실행할까, 지금 대화에서 이어서 할까? (**새 대화**)
- Q9. 대시보드는 프로젝트당 하나로 시작할까? (**하나. 파일 형식은 나중에 여러 개로 늘릴 수 있게 둔다**)

## 5. 확인이 필요한 곳 (구현 첫날에 볼 것)

- DuckDB 파이썬의 `get_table_names`가 설치된 버전에 있는지(A1). 없으면 카탈로그 이름 맞추기만 쓴다.
- 현재 인쇄 스타일이 차트와 근거 구역을 포함하는지(A5).
- `wiki_fs.create`로 본문이 있는 `reviewed` 페이지를 바로 만들 때 기존 초안·자동저장 규칙과 부딪히지 않는지(A2).
- `static/chart.js`의 그리기 함수를 대시보드에서 가져다 쓰는 방법(지금은 `slides.js`의 `chartNode`가 감싼다)(B6).
- 회사 PC에서의 동작은 어느 것도 확인하지 않았다. 구현 뒤 실사용 검증 목록에 넣는다.
