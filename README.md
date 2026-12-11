# askdb

폴더나 GitHub 저장소를 지정하면, 그 자료를 DuckDB 한 곳에 모으고 AI 분석가가 SQL로 탐색해 표·차트로 답합니다.

## 1. 아키텍처

```
 로컬 폴더 ─┐                        ┌──────────── warehouse.duckdb ────────────┐
 GitHub ────┼─ 수집(ingest) ───────▶ │ raw.*    원본 그대로(CSV·JSON·Parquet·    │
            │  sources.py ingest.py  │          SQLite·Excel·git 커밋)           │
 (원본은    │                        │ docs.*   문서·코드 청크 + BM25 검색 색인  │
  읽기만)   │  정제 model.py ──────▶ │ model.*  정제 뷰 + semantic/models/*.sql  │
            │                        │ agents.* 메타데이터(진입점·지표·조인)     │
 semantic/overrides.yml (사람 검수) ▶└───────────────────┬──────────────────────┘
                                                         │ 읽기 전용 · 파일/네트워크 차단
                                              MCP 서버 (조회 도구: run_sql)
                                                         │
                               AI 에이전트 (OpenCode / Claude) ──▶ 터미널 답 + HTML 표/차트
```

- 소스별 MCP·API 연결이 없습니다. 모든 소스는 한 DB에 있으므로 소스 간 JOIN이 됩니다.
- 시스템 프롬프트에는 스키마가 없습니다. 에이전트가 `agents.root`부터 읽습니다.

```
askdb/                     프로그램
  sources.py               폴더·GitHub 등록, clone/pull, 커밋 이력
  ingest.py                파일 → raw.*, docs.*
  model.py                 model 뷰, 프로파일, 조인 추정, agents.* 생성
  sql/agents_schema.sql    AGENTS 스키마 DDL
  sql/search.sql           문서 검색 색인
  db.py                    읽기 전용 SQL 실행기
  mcp_server.py            MCP 서버
  agent.py chart.py        분석 루프, 리포트
  backends.py              AI 연결: 설정, 실행, 연결 테스트, 진단
  cli_opencode.py          OpenCode의 인자·설정 키·출력 형식 (이 파일만 알고 있음)
  osdep.py                 Windows와 macOS/Linux의 차이
  evals.py cli.py
examples/shop/             샘플 데이터·검수본·평가 셋
<프로젝트 폴더>/            대상마다 하나 (Git 관리 권장)
  project.yaml             대상 목록
  semantic/overrides.yml   사람이 검수하는 정의  ← Git
  semantic/models/*.sql    직접 작성하는 정제 모델 ← Git
  semantic/generated.yml   자동 추정(덮어씀)
  evals.yml                평가 셋 ← Git
  warehouse.duckdb repos/ artifacts/   (Git 제외)
```

## 2. 설치와 샘플 실행

Python 3.11 이상.

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/askdb init projects/shop && .venv/bin/askdb add projects/shop examples/shop/data --name shop
```

```bash
cp examples/shop/overrides.yml projects/shop/semantic/ && cp examples/shop/evals.yml projects/shop/
```

```bash
.venv/bin/askdb sync projects/shop && .venv/bin/askdb eval projects/shop --gold-only
```

질문하려면 [AI 연결](#ai-연결)이 필요합니다.

```bash
.venv/bin/askdb ask projects/shop "월별 매출을 차트로 보여줘"
```

## AI 연결

askdb 자체는 AI 키나 서버 주소를 받지 않습니다. 두 가지 연결 방식이 있습니다.

| 연결 방식 | 무엇을 쓰나 | 선택 |
|---|---|---|
| OpenCode (기본) | 이 컴퓨터에 설치된 OpenCode 2 이상과, 거기에 이미 연결한 모델(사내 LLM 등) | `opencode`가 있으면 자동 |
| Claude API | `ant auth login` 또는 `ANTHROPIC_API_KEY` | 직접 골라야 함 |

askdb는 OpenCode의 설정·로그인 파일을 읽거나 바꾸지 않습니다. 실행할 때마다 임시 폴더에 제한 설정을 만들어 OpenCode가 askdb의 조회 도구만 쓰게 합니다. 한 연결이 실패하면 오류를 보여 줄 뿐, 다른 연결이나 모델로 넘어가지 않습니다.

> **Claude API를 쓰던 경우 달라진 점:** 이제 `ANTHROPIC_API_KEY`가 있어도 자동으로 선택되지 않습니다. `askdb settings --backend claude_api` 를 한 번 실행하세요(또는 환경 변수 `ASKDB_BACKEND=claude_api`).

### 설정과 진단

```bash
.venv/bin/askdb settings                                  # 지금 연결 방식·모델·준비 상태
.venv/bin/askdb settings --backend opencode --model 제공자/모델   # --model "" 은 기본 모델
.venv/bin/askdb doctor                                    # 연결 테스트 + 진단 결과
.venv/bin/askdb doctor --no-model                         # 모델에 아무것도 보내지 않는 진단
```

- OpenCode는 **연결 테스트를 통과해야** 질문할 수 있습니다. 웹 화면의 "AI 연결 필요" → "연결 테스트", 또는 `askdb doctor`를 실행하세요. 연습용 데이터로 모델에 짧은 요청을 한 번 보냅니다. 모델, OpenCode 버전, 제한 설정이 바뀌면 다시 테스트해야 합니다.
- `askdb doctor` 출력은 비밀값·주소·홈 폴더 경로를 가립니다. 완전하지 않으니 붙여 넣어 보내기 전에 확인하세요.
- OpenCode를 `PATH`에서 찾지 못하면 환경 변수 `ASKDB_OPENCODE_BIN`에 실행 파일의 절대 경로를 지정하세요. 화면에서는 이 경로를 바꿀 수 없습니다.
- 답을 기다리는 한도는 300초입니다(`ASKDB_CLI_TIMEOUT`).
- 설정은 `~/.config/askdb/settings.json`(Windows는 `%APPDATA%\askdb\settings.json`)에 저장됩니다. 비밀값은 들어가지 않습니다. 위치는 `ASKDB_CONFIG_DIR`로 바꿀 수 있습니다.
- Claude API의 모델 기본값은 `claude-opus-5-5`이며 `askdb settings --model` 또는 `ASKDB_MODEL`로 바꿀 수 있습니다.

### 무엇이 전송되나

- OpenCode: 질문과 조회 결과는 OpenCode에 연결된 모델로 전송됩니다. 어디로 보낼지는 OpenCode 설정이 정합니다.
- Claude API: 질문과 조회 결과는 Anthropic(외부)의 Claude API로 전송됩니다.

자료 원본 파일은 보내지 않습니다. 질문, askdb가 실행한 조회의 결과, 문서에서 찾은 구절이 전송됩니다.

### 한계

- Linux·macOS에서는 질문, 이전 답의 요약, SQL이 OpenCode의 실행 인자로 전달됩니다. 같은 컴퓨터의 다른 사용자가 프로세스 목록(`ps`)에서 볼 수 있으므로, 여러 사람이 함께 로그인하는 서버에서는 주의하세요. Linux는 인자 하나가 약 128KB를 넘으면 실행할 수 없어, 대화가 길어지면 "새 대화"를 눌러야 합니다.
- 이미 `OPENCODE_CONFIG`를 설정해 둔 경우 그 값은 그대로 두고, 제한 설정은 임시 작업 폴더의 `opencode.json`으로만 전달합니다. `askdb doctor`에 `설정됨(유지)`로 표시됩니다.
- OpenCode를 실행할 때 `NO_PROXY`에 `127.0.0.1`, `localhost`, `::1`을 더합니다.
- OpenCode 설정에 직접 추가한 플러그인·훅은 OpenCode가 정하는 대로 실행됩니다. 연결 테스트는 "금지한 일이 실제로 일어나지 않았다"는 **동작으로 본 증거**이지 보장이 아닙니다. 질문할 때마다 허용되지 않은 도구 호출과 작업 폴더의 새 파일을 감시하고, 발견하면 중단한 뒤 연결 테스트를 다시 요구합니다.
- OpenCode의 실행 방식은 아직 실제 설치본으로 확인되지 않았습니다. 형식이 다르면 연결 테스트가 실패하고 askdb는 OpenCode를 쓰지 않습니다. 이때 `askdb doctor` 결과를 보내 주세요.
- Windows 지원은 아직 실제 Windows에서 확인되지 않았습니다. `sync`는 아직 macOS/Linux에서만 동작합니다.

## 웹 화면

```bash
.venv/bin/askdb web                    # 작업 공간 기본값 projects/ , --port 8765, --no-open
```

- 브라우저가 `127.0.0.1` 주소(실행할 때마다 새로 만드는 토큰 포함)로 열립니다. 이 컴퓨터에서만 접속할 수 있습니다.
- 대상 추가·동기화, 질문, 검수, SQL을 한 화면에서 씁니다. 화면은 "자동 · 앱 · 데스크톱" 중에서 고릅니다.
- 화면에는 키를 입력하지 않습니다. 연결 방식은 [AI 연결](#ai-연결)에서 정합니다.
- 질문과 **조회 결과는 선택한 AI 연결의 모델로 전송됩니다.** 대화는 서버를 끄면 사라집니다.
- 검수 버튼은 `overrides.yml`의 해당 줄만 고치며, 다음 동기화부터 반영됩니다.

## 3. 내 자료를 대상으로 하기

```bash
.venv/bin/askdb init projects/mine
.venv/bin/askdb add projects/mine ~/path/to/folder --exclude 'backups/*'
.venv/bin/askdb add projects/mine owner/repo          # 접근 확인 생략: --no-verify
.venv/bin/askdb sync projects/mine
.venv/bin/askdb review projects/mine
.venv/bin/askdb chat projects/mine
```

- 비공개 저장소는 이 컴퓨터의 git 인증을 그대로 씁니다. 토큰을 askdb에 넣지 않습니다.
- `sync`는 전체를 다시 만듭니다. 갱신 주기가 필요하면 cron/launchd에 `askdb sync`를 등록하세요.
- 실패한 소스·모델, `overrides.yml`의 잘못된 항목은 건너뛰고 `agents.root`(section `problem`)와 `askdb review`에 남깁니다. `askdb sync --strict`는 문제가 있으면 기존 웨어하우스를 바꾸지 않고 실패합니다.

`project.yaml`의 소스마다 아래 키를 쓸 수 있습니다.

| 키 | 뜻 |
|---|---|
| `include` | 이 패턴(상대 경로 또는 파일 이름)의 파일만 적재 (`add --include`) |
| `exclude` | 이 패턴의 파일은 제외 (`add --exclude`) |
| `max_tables` | 소스당 테이블 수 상한 (기본 200) |
| `keep_columns` | 민감 컬럼으로 자동 제외되는 컬럼 중 남길 것 (`email` 또는 `shop__users.email` 패턴). 셀 값 가림은 그대로 적용 |
| `drop_columns` | 추가로 제외할 컬럼 (`keep_columns`보다 우선) |

같은 이름의 데이터 파일이 여러 개면(`orders.csv`, `orders.json`) 테이블 이름에 확장자가 붙습니다.

### API 키 없이: 다른 AI 도구에 MCP로 연결

```bash
claude mcp add askdb -- "$PWD/.venv/bin/askdb" mcp "$PWD/projects/mine"
```

시스템 지시에는 `askdb/agent.py`의 `SYSTEM` 문장을 쓰면 됩니다.

## 4. 사람 검수 체크포인트

`askdb review`가 아래를 모아 보여 줍니다. 확인한 것만 `overrides.yml`에 `status: reviewed`로 적습니다.

| 항목 | 확인할 것 |
|---|---|
| 지표(metrics) | 환불·취소·세금, 기간 기준, 분모 정의, 시간대 |
| 추정 조인(inferred) | 키 의미가 같은지, 1:N 중복 합산 위험. 틀리면 `status: rejected` |
| 그레인(grain) | 1행이 정말 그 단위인지 (`(추정)` 표시) |
| 적재 제외(agents.skipped) | 필요한 파일이 빠졌는지, 비밀값이 아닌지 |

복잡한 정제(중복 제거, 코드값 해석, 소스 통합)는 `semantic/models/10_orders.sql`처럼 작성합니다.

```sql
CREATE OR REPLACE VIEW model.orders AS
SELECT DISTINCT ON (order_id) * FROM raw.shop__orders ORDER BY order_id, order_date DESC;
```

dbt를 쓰고 싶다면 `warehouse.duckdb`에 `dbt-duckdb`를 붙일 수 있지만, `sync`가 DB를 새로 만들므로 sync 뒤에 실행해야 하고 `agents.*`에는 반영되지 않습니다. 기본 경로는 위 SQL 파일입니다.

## 5. 평가(Eval) 설계

테스트는 `pytest`(모델 호출 없음)이고, 실제 Claude API를 부르는 확인은 인증이 있을 때 `pytest -m live`로 실행합니다.


`evals.yml`의 사례 하나는 질문 + 정답 SQL(`gold_sql`)입니다.

1. **정답 검증**: `askdb eval <p> --gold-only`. 모델 호출 없이 정답 SQL 결과를 손계산 값(`expected_rows`)과 비교합니다.
2. **에이전트 평가**: `askdb eval <p> --repeat 3`. SQL 문자열이 아니라 **결과 집합**을 비교합니다(컬럼 이름·순서·추가 컬럼 무시, 순서가 의미 있으면 `ordered: true`). `agents.*`를 조회하지 않고 맞힌 답은 실패입니다.
3. 결과·쿼리 수·토큰은 `artifacts/eval-*.json`에 남습니다.

처음에는 20~30문항을 권합니다: 단순 집계, 기간 필터, 조인, 비율 지표, 제외 규칙(환불 등), 데이터가 없는 질문, 모호한 질문(`expect: clarify`). 실제로 틀린 질문은 그때마다 추가합니다. 실패하면 프롬프트보다 `overrides.yml`의 설명·지표를 먼저 고칩니다. `clarify` 채점은 되묻기·가정 명시 여부만 보는 느슨한 기준이라 답변은 직접 읽어 확인하세요.

## 6. 보안 범위와 한계

- SQL 실행은 SELECT 1문, 읽기 전용, 파일·네트워크 접근 차단, 30초·행 수 제한입니다. 에이전트에 가는 결과는 1000행·약 60KB까지입니다.
- `.env`·키 파일, 심볼릭 링크, 이름이 민감한 컬럼은 적재하지 않습니다. 문서와 표의 셀에서 비밀값 패턴은 `[REDACTED]`로 가리고 나머지는 적재합니다(중첩 값 컬럼은 통째로 제외). **패턴 기반이라 완전하지 않습니다.** 민감한 폴더는 `--exclude`로 빼세요.
- 질문과 **조회 결과는 선택한 AI 연결의 모델로 전송됩니다**([AI 연결](#ai-연결)).
- 저장소 문서에 숨은 지시(프롬프트 인젝션)가 있어도 도구는 읽기만 가능하지만, 답 내용은 영향받을 수 있습니다. 중요한 답은 SQL을 확인하세요.
- 문서 검색은 단어·글자 기반(BM25 계열)입니다. 임베딩 검색은 넣지 않았습니다.
- Word(`.docx`)·PowerPoint(`.pptx`)는 본문 글자만 적재합니다. PDF·이미지는 적재하지 않습니다(`agents.skipped`에 표시).
