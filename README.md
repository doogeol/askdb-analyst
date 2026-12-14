# askdb

**askdb는 문서를 "찾아서 읽어 주는" 도구가 아니라, 데이터를 "직접 계산해서 답하는" AI 분석가입니다.**

## RAG와 무엇이 다른가

흔히 쓰는 RAG(검색 증강 생성)는 자료를 조각으로 잘라 벡터로 바꾼 뒤, 질문과 비슷한 조각 몇 개를 골라 AI에게 읽힙니다. 설명 문서를 찾는 데에는 좋지만, "지난달 지역별 매출 합계" 같은 질문에는 약합니다. 뽑힌 몇 조각만 보고는 전체를 더할 수 없기 때문입니다.

askdb는 표 데이터를 조각내지 않고 DuckDB에 그대로 넣습니다. 질문을 받으면 **AI가 SQL을 만들어 실행**하고, 그 결과로 답합니다.

| | 일반적인 RAG | askdb |
|---|---|---|
| 표 데이터 | 조각 몇 개를 AI가 읽음 | SQL로 **전체 행을 계산** |
| 합계·건수·평균 | AI가 읽은 범위에서 추정 | 데이터베이스가 계산 |
| 여러 자료 연결 | 어려움 | 한 데이터베이스 안에서 JOIN |
| 답의 근거 | 비슷했던 문장 | **실행한 SQL과 문서**를 확인 |
| 문서·코드 | 벡터 검색 | BM25 낱말 검색 (임베딩·벡터 DB 없음) |

한계도 분명합니다. AI가 만든 SQL이 틀릴 수 있으니 중요한 숫자는 근거를 확인하세요. 문서에 쓴 말과 질문의 낱말이 다르면 문서를 못 찾을 수 있습니다.

폴더·GitHub 저장소·웹사이트를 지정하면, 그 자료를 DuckDB 한 곳에 모으고 AI 분석가가 SQL로 탐색해 표·차트로 답합니다. 질문, 문서 조각, 조회 결과는 연결한 AI 모델로 전송됩니다.

## 1. 아키텍처

```
 로컬 폴더 ─┐                        ┌──────────── warehouse.duckdb ────────────┐
 GitHub ────┤                        │                                          │
 웹사이트 ──┼─ 수집(ingest) ───────▶ │ raw.*    원본 그대로(CSV·JSON·Parquet·    │
            │  sources.py ingest.py  │          SQLite·Excel·git 커밋·웹 목록)   │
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
  sources.py               폴더·GitHub·웹사이트 등록, clone/pull, 커밋 이력
  website.py               웹사이트 수집(주소 검사, robots.txt, 본문·표 추출, 사본 관리)
  ingest.py                파일 → raw.*, docs.*
  model.py                 model 뷰, 프로파일, 조인 추정, agents.* 생성
  sql/agents_schema.sql    AGENTS 스키마 DDL
  sql/search.sql           문서 검색 색인
  db.py                    읽기 전용 SQL 실행기
  web.py static/           웹 화면
  chats.py                 대화 저장, 폴더·검색·내보내기, 답변 시간 기록
  md.py slides.py          Markdown 처리, 슬라이드와 .pptx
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
  chats/                   웹 화면의 대화 (Git 제외)
  warehouse.duckdb repos/ sites/ artifacts/   (Git 제외)
```

## 2. 설치와 샘플 실행

Python 3.11 이상과 Git이 필요합니다. 아래 설치는 저장소 폴더에서 한 번만 합니다.

### macOS

Python은 python.org 설치 프로그램이나 `brew install python@3.12`, Git은 `xcode-select --install`.

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
```

### Linux

```bash
sudo apt install python3 python3-venv git      # 다른 배포판은 같은 패키지를 설치
python3 -m venv .venv && .venv/bin/pip install -e .
```

### Windows (PowerShell)

python.org의 Python 3.11 이상("Add python.exe to PATH" 선택)과 Git for Windows를 설치합니다.

```powershell
py -3.12 -m venv .venv          # 설치한 버전에 맞게 (3.11이면 py -3.11)
.venv\Scripts\pip install -e .
.venv\Scripts\askdb doctor --output doctor.txt
```

- `Activate.ps1`을 쓰지 않으므로 PowerShell 실행 정책과 상관없습니다.
- 이 문서의 `.venv/bin/askdb`는 Windows에서 `.venv\Scripts\askdb`입니다. 경로는 `C:\Users\이름\Documents\매출`처럼 적습니다.
- 진단 결과는 `>` 대신 `--output`으로 저장합니다. PowerShell 5의 `>`는 한글을 깨뜨립니다.
- OpenCode 위치는 `where.exe opencode`로 확인합니다. 지정하려면 `$env:ASKDB_OPENCODE_BIN = "C:\...\opencode.exe"`.
- **긴 경로:** 260자를 넘는 파일은 읽지 못할 수 있습니다. 관리자 권한으로 `LongPathsEnabled`를 켤 수 있으나 회사 정책으로 막혀 있을 수 있습니다. 그러면 자료를 `C:\data` 같은 짧은 폴더에 두세요.

```powershell
New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name LongPathsEnabled -Value 1 -PropertyType DWord -Force
```

0.6.0은 `python-pptx`(와 그 의존 패키지)를 새로 씁니다. 이전 버전에서 올렸다면 위 `pip install -e .`를 다시 실행하세요.

PyPI가 막힌 회사에서는 `pip install --index-url <사내 미러> -e .`를 쓰세요. 테스트를 돌리려면 `-e '.[dev]'`로 설치합니다.

### 문서 형식

`.docx`·`.pptx`·`.hwpx`는 추가 패키지 없이 읽습니다. `.pdf`와 `.hwp`는 선택 패키지(pypdf, olefile)가 필요합니다.

```bash
.venv/bin/pip install -e '.[docs]'     # Windows: .venv\Scripts\pip install -e ".[docs]"
```

패키지가 없어도 `sync`는 실패하지 않으며 해당 파일을 이유와 함께 `agents.skipped`에 남깁니다. 지금 읽을 수 있는 형식은 `askdb doctor`의 "문서 형식"에 나옵니다. 스캔한 이미지만 있는 PDF의 글자 인식(OCR)은 하지 않습니다.

소스 코드와 설정 파일(`.py` `.js` `.ts` `.java` `.go` `.sql` `.yml` `.vue` `.scala` `.xml` `.gradle` `.properties` `.tf` `.ps1` 등)과 확장자가 없는 작은 UTF-8 글자 파일도 `docs.chunks`에 읽습니다(파일 하나 1MB까지). 확장자 없는 파일은 점(`.`)으로 시작하는 파일·폴더 안의 것과 이름이 비밀값을 뜻하는 것은 열지 않습니다. 이전 버전에서 만든 프로젝트는 **다시 동기화(`sync`)해야** 새 형식이 들어갑니다.

### 샘플 실행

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
.venv/bin/askdb doctor --output doctor.txt                # 화면 대신 UTF-8 파일로 저장
```

- OpenCode는 **연결 테스트를 통과해야** 질문할 수 있습니다. 웹 화면의 **설정 → AI 연결 → 연결 테스트**, 또는 `askdb doctor`를 실행하세요. 연습용 데이터로 모델에 짧은 요청을 한 번 보냅니다. 모델, OpenCode 버전, 제한 설정이 바뀌면 다시 테스트해야 합니다.
- `askdb doctor` 출력은 비밀값·주소·홈 폴더 경로를 가립니다. 완전하지 않으니 붙여 넣어 보내기 전에 확인하세요.
- OpenCode를 `PATH`에서 찾지 못하면 환경 변수 `ASKDB_OPENCODE_BIN`에 실행 파일의 절대 경로를 지정하세요. 화면에서는 이 경로를 바꿀 수 없습니다.
- 답을 기다리는 한도는 30분입니다(`ASKDB_CLI_TIMEOUT`, 초 단위). 도중에 '중지'를 누를 수 있습니다.
- 설정은 `~/.config/askdb/settings.json`(Windows는 `%APPDATA%\askdb\settings.json`)에 저장됩니다. 비밀값은 들어가지 않습니다. 위치는 `ASKDB_CONFIG_DIR`로 바꿀 수 있습니다.
- Claude API의 모델 기본값은 `claude-opus-5-5`이며 `askdb settings --model` 또는 `ASKDB_MODEL`로 바꿀 수 있습니다.

### 무엇이 전송되나

- OpenCode: 질문, 관련 문서 조각과 조회 결과는 OpenCode에 연결된 모델로 전송됩니다. 어디로 보낼지는 OpenCode 설정이 정합니다.
- Claude API: 질문, 관련 문서 조각과 조회 결과는 Anthropic(외부)의 Claude API로 전송됩니다.

자료 원본 파일을 통째로 보내지는 않지만, **질문마다 askdb가 문서·코드를 미리 검색해 맞는 조각(최대 5개, 합계 약 6,000자)을 질문과 함께 보냅니다.** 모델이 문서를 조회하지 않아도 전송됩니다. 조각은 비밀값 가림을 거친 저장본에서 가져오며, 웹 화면의 답에는 "참고한 파일"로 표시됩니다. 그 밖에 askdb가 실행한 조회의 결과, 모델이 조회한 문서 구절, 같은 대화의 이전 질문과 답의 요약(웹 화면은 최근 8개, 24,000자까지)이 전송됩니다.

### 한계

- Linux·macOS에서는 질문, 관련 문서 조각, 이전 답의 요약, SQL이 OpenCode의 실행 인자로 전달됩니다. 같은 컴퓨터의 다른 사용자가 프로세스 목록(`ps`)에서 볼 수 있으므로, 여러 사람이 함께 로그인하는 서버에서는 주의하세요. Linux는 인자 하나가 약 128KB를 넘으면 실행할 수 없어, 대화가 길어지면 "새 대화"를 눌러야 합니다.
- 이미 `OPENCODE_CONFIG`를 설정해 둔 경우 그 값은 그대로 두고, 제한 설정은 임시 작업 폴더의 `opencode.json`으로만 전달합니다. `askdb doctor`에 `설정됨(유지)`로 표시됩니다.
- OpenCode를 실행할 때 `NO_PROXY`에 `127.0.0.1`, `localhost`, `::1`을 더합니다.
- OpenCode 설정에 직접 추가한 플러그인·훅은 OpenCode가 정하는 대로 실행됩니다. 연결 테스트는 "금지한 일이 실제로 일어나지 않았다"는 **동작으로 본 증거**이지 보장이 아닙니다. 질문할 때마다 허용되지 않은 도구 호출과 작업 폴더의 새 파일을 감시하고, 발견하면 중단한 뒤 연결 테스트를 다시 요구합니다.
- OpenCode의 실행 방식은 아직 실제 설치본으로 확인되지 않았습니다. 형식이 다르면 연결 테스트가 실패하고 askdb는 OpenCode를 쓰지 않습니다. 이때 `askdb doctor` 결과를 보내 주세요.
- Windows 지원은 아직 실제 회사 Windows PC에서 확인되지 않았습니다.
- 실제 OpenCode 2.3.2로 질문 3개를 동시에 처리하는 것은 macOS에서 시험용 모델 서버로만 확인했습니다(질문마다 `opencode serve` 하나, 텍스트 모드에서는 한 서버에 `run` 여러 번). 회사 PC와 실제 모델로는 확인되지 않았습니다. 동시에 물을 때만 실패하면 `ASKDB_MAX_ASKS=1`로 실행하세요.
- Windows에서 OpenCode가 `.cmd`(npm 설치)이면 연결 테스트가 실패할 수 있습니다. 그때는 `opencode.exe` 경로를 지정하세요.

## OpenCode 연결 확인 범위

OpenCode 2.3.2 (macOS)에서 이 컴퓨터 안의 대역 모델로 연결 테스트 4단계와 질문을 확인했습니다. askdb 는 질문마다
`opencode serve` 를 비밀번호가 걸린 127.0.0.1 전용으로 띄워 조회 도구가 연결된 뒤에 묻고, 끝나면 종료합니다.
OpenCode 의 자체 모델(`opencode/...`)은 쓰지 않습니다.

도구 호출(function calling)을 못 하는 모델도 씁니다. 연결 테스트가 자동으로 판별해, AI 가 SQL 을 글로 답하면
askdb 가 읽기 전용으로 실행해 결과를 보여 주는 'SQL 답변 방식'으로 바꿉니다.

## 원격 저장소는 읽기만 합니다

askdb 는 github.com 과 사내 git 서버에 `ls-remote`·`clone`·`fetch` 만 실행합니다. 그 밖의 git 명령은 코드에서 거절하고,
받아온 복사본은 push 주소를 막아 둡니다. 웹사이트 수집도 페이지를 읽기(GET)만 합니다.

## 웹 화면

```bash
.venv/bin/askdb web                    # 작업 공간 기본값 projects/ , --port 8765, --no-open, --window browser
.venv/bin/askdb web --window app       # 주소창이 없는 전용 창
```

- `127.0.0.1`에서만 접속할 수 있습니다. 자동으로 열리는 주소에는 한 번만 쓸 수 있는 접속표(60초)가 들어 있고, 터미널에는 다시 열 수 있는 `?token=` 주소가 표시됩니다(실행할 때마다 새로 만듭니다).
- `--window app`(환경 변수 `ASKDB_WINDOW=app`)은 Edge나 Chrome의 전용 창으로 엽니다. 둘 다 없으면 기본 브라우저로 열고, 화면이 없는 Linux에서는 주소만 출력합니다. `ASKDB_WINDOW=app|browser`는 `--window`보다 우선합니다. 전용 창은 Windows와 Linux에서 확인되지 않았습니다. 회사 정책 때문에 열리지 않으면 `browser`를 쓰세요.
- 화면은 **질문 · 자료 · 기준 · SQL · 설정** 다섯 개입니다. 처음에는 자료를 추가하고 동기화한 뒤 질문합니다.
- 웹 화면의 "자료"는 명령줄의 "대상"(`askdb add`)이고, "기준"은 `askdb review`의 검수 항목입니다.
- 화면에는 키를 입력하지 않습니다. 연결 방식은 [AI 연결](#ai-연결)에서 정합니다.
- 질문, 관련 문서 조각과 **조회 결과는 선택한 AI 연결의 모델로 전송됩니다**([무엇이 전송되나](#무엇이-전송되나)).
- 기준 화면의 버튼은 `overrides.yml`의 해당 줄만 고치며, 다음 동기화부터 반영됩니다.
- 자료 화면은 동기화에서 제외한 파일의 수를 이유별로 보여 줍니다.

### 화면 구성

- **데스크톱 모드**(너비 1024px 이상): 왼쪽 활동 막대(프로젝트 전환, 화면 이동, 테마, 설정), 대화 탐색기, 본문, 아래 상태 막대. 탐색기 너비는 끌어서 바꾸고 `Ctrl/⌘+B`로 접습니다.
- **앱 모드**(좁은 화면·휴대폰 폭): 아래 탭과, ☰로 여는 대화 서랍.
- 화면 모드(자동 · 앱 · 데스크톱)와 테마(자동 · 밝게 · 어둡게)는 설정에서 고릅니다.

### 대화

- 탐색기에서 폴더를 만들고, 대화를 고정·검색(제목, 질문, 답)·이름 바꾸기·이동·삭제합니다. 데스크톱 모드에서는 끌어 놓아 옮길 수 있고, 앱 모드에서는 ⋯ › 이동을 씁니다.
- **새 창**으로 대화를 따로 열 수 있고, 여러 대화에서 동시에 물을 수 있습니다. 한 대화에는 한 번에 하나씩 묻습니다.
- 동시에 답하는 수는 환경 변수 `ASKDB_MAX_ASKS`(기본 3, 1~8)로 정합니다. 넘는 질문은 차례를 기다리며(5개까지), `1`이면 하나씩 답합니다. 동기화 중에는 질문할 수 없고, 답하는 동안에는 동기화할 수 없습니다.
- 답을 기다리는 동안 진행 단계와 실행한 쿼리를 보여 줍니다. 예상 시간은 **같은 연결·모델로 이 프로젝트에서 답한 최근 기록**으로만 계산하며, 기록이 없으면 알 수 없다고 표시합니다.

### 답에서 할 수 있는 것

- Markdown과 코드 색 표시. 답의 링크는 주소를 확인하는 창을 거쳐 열며, 이미지는 불러오지 않습니다.
- HTML을 요청하면 미리보기를 보여 줍니다. **스크립트와 외부 자원은 차단됩니다.**
- 발표 자료를 요청하면 슬라이드로 보여 줍니다. 어느 답이든 "슬라이드" 버튼으로 만들 수 있고 `.pptx`로 받습니다.
- 대화를 `.md` 파일로 내보냅니다(결과 표는 50행까지). 답마다 표 복사, CSV, 답 복사를 할 수 있습니다.

### 대화 저장

대화는 서버를 꺼도 남으며 `<프로젝트 폴더>/chats/`에 저장됩니다.

| 파일 | 내용 |
|---|---|
| `index.json` | 폴더와 대화 목록 |
| `<대화 ID>.jsonl` | 대화마다 하나: 질문, 답, **조회 결과 행(답마다 최대 500행), SQL** |
| `timings.json` | 모델별 답변 시간 |
| `trash/` | 삭제한 대화 |

- **대화 파일에는 데이터가 암호화 없이 들어 있습니다.** `chats/`는 새 프로젝트의 `.gitignore`에 포함되며, 폴더 안에도 `.gitignore`를 두어 기존 프로젝트에서도 Git에 올라가지 않게 합니다. 프로젝트 폴더를 복사하거나 공유할 때는 주의하세요.
- 삭제한 대화는 `chats/trash/`로 옮겨지고, 30일이 지난 것은 이후 `askdb web`을 쓸 때 지웁니다. 화면에 복원 버튼은 없습니다. 되살리려면 서버를 끄고 `.jsonl` 파일을 `chats/`로 옮긴 뒤 `chats/index.json`을 지우세요. 목록을 파일에서 다시 만들지만 **폴더 구조, 고정, 직접 바꾼 제목은 없어집니다**(지우기 전에 `index.json`을 따로 보관하세요).

## 3. 내 자료를 대상으로 하기

```bash
.venv/bin/askdb init projects/mine
.venv/bin/askdb add projects/mine ~/path/to/folder --exclude 'backups/*'
.venv/bin/askdb add projects/mine owner/repo          # 접근 확인 생략: --no-verify
.venv/bin/askdb add projects/mine https://wiki.example.com/guide/ --max-pages 100
.venv/bin/askdb add projects/mine https://example.com/notice.html --single   # 이 페이지만
.venv/bin/askdb sync projects/mine
.venv/bin/askdb review projects/mine
.venv/bin/askdb chat projects/mine
```

- 비공개 저장소는 이 컴퓨터의 git 인증을 그대로 씁니다. 토큰을 askdb에 넣지 않습니다.
- `sync`는 전체를 다시 만듭니다. 갱신 주기가 필요하면 cron/launchd에 `askdb sync`를 등록하세요.
- 실패한 소스·모델, `overrides.yml`의 잘못된 항목은 건너뛰고 `agents.root`(section `problem`)와 `askdb review`에 남깁니다. `askdb sync --strict`는 문제가 있으면 기존 웨어하우스를 바꾸지 않고 실패합니다.

### 웹사이트

- 시작 주소와 **같은 호스트·포트·프로토콜**에서, 시작 경로 아래의 페이지를 링크 순서(너비 우선)로 `max_pages`(기본 50, 1~500)까지 모읍니다. `/docs`는 `/docs/...`, `/docs/intro.html`은 `/docs/` 아래가 범위입니다.
- 페이지마다 글자 파일 하나가 `sites/` 아래에 저장되어 `docs.search`로 검색됩니다. 페이지 목록은 `raw.<소스>__pages (url, path, title, fetched_at, state)`, 머리글이 있는 단순한 표는 `raw.<소스>__<페이지>_t<k>` 테이블이 됩니다.
- 로그인이 필요한 사이트, JavaScript로 화면을 그리는 사이트, PDF 등 첨부 파일은 지원하지 않습니다. `exclude`는 URL 경로 패턴(`blog/*`)이고 `include`는 쓸 수 없습니다.
- `sync`마다 다시 수집합니다. 일부 페이지를 못 받으면 이전 사본을 `state=stale`로 남기고, 사이트에 접속할 수 없으면 이전 사본 전체를 그대로 씁니다. 단, 연결하지 않는 주소로 판정되면 이전 사본이 있어도 그 소스는 실패합니다. `--no-pull`은 사본이 있으면 접속하지 않습니다.
- `project.yaml`의 `network`(`public`/`private`)는 추가할 때 askdb가 기록합니다. 직접 고치지 마세요.

```yaml
- name: wiki_example_com
  type: site
  url: https://wiki.example.com/guide/
  dir: wiki_example_com_1a2b3c4d
  network: private
  max_pages: 50
```

### 소스 설정

`project.yaml`의 소스마다 아래 키를 쓸 수 있습니다.

| 키 | 뜻 |
|---|---|
| `include` | 이 패턴(상대 경로 또는 파일 이름)의 파일만 적재 (`add --include`) |
| `exclude` | 이 패턴의 파일은 제외 (`add --exclude`) |
| `max_tables` | 소스당 테이블 수 상한 (기본 200) |
| `keep_columns` | 민감 컬럼으로 자동 제외되는 컬럼 중 남길 것 (`email` 또는 `shop__users.email` 패턴). 셀 값 가림은 그대로 적용 |
| `drop_columns` | 추가로 제외할 컬럼 (`keep_columns`보다 우선) |

`include`·`exclude` 패턴은 모든 OS에서 대소문자를 구분하지 않습니다. 심볼릭 링크와 Windows 정션은 따라가지 않으며, OneDrive의 "온라인 전용" 파일은 내려받지 않고 제외 목록에 남깁니다.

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
- `.env`·키 파일, 심볼릭 링크(Windows 정션 포함), 이름이 민감한 컬럼은 적재하지 않습니다. 문서와 표의 셀에서 비밀값 패턴은 `[REDACTED]`로 가리고 나머지는 적재합니다(중첩 값 컬럼은 통째로 제외). **패턴 기반이라 완전하지 않습니다.** 민감한 폴더는 `--exclude`로 빼세요.
- 질문, 관련 문서 조각과 **조회 결과는 선택한 AI 연결의 모델로 전송됩니다**([AI 연결](#ai-연결)).
- 웹 화면의 대화는 조회 결과를 포함해 [`chats/`에 저장됩니다](#대화-저장).
- 저장소 문서에 숨은 지시(프롬프트 인젝션)가 있어도 도구는 읽기만 가능하지만, 답 내용은 영향받을 수 있습니다. 중요한 답은 SQL을 확인하세요.
- 문서 검색은 단어·글자 기반(BM25 계열)입니다. 임베딩 검색은 넣지 않았습니다.
- Word(`.docx`)·PowerPoint(`.pptx`)·PDF·한글(`.hwp`, `.hwpx`)은 본문 글자만 적재합니다([문서 형식](#문서-형식)). 이미지는 적재하지 않습니다(`agents.skipped`에 표시).

### 웹사이트 수집

- 직접 입력한 호스트는 사내(내부망) 주소여도 됩니다. 루프백·링크 로컬·클라우드 메타데이터·예약 주소에는 어떤 경우에도 연결하지 않습니다.
- 수집은 입력한 주소의 프로토콜·호스트·포트 밖으로 나가지 않습니다(리디렉션·링크 포함). 공개 주소로 등록한 호스트가 나중에 내부 주소로 바뀌면 오류입니다. 의도한 변경이면 대상을 지우고 다시 추가하세요.
- 남는 위험: 직접 입력한 호스트 이름이 내부 주소로 풀리면 내부망 사이트로 믿습니다.
- TLS 인증서는 항상 검증하며 끄는 방법이 없습니다. Windows와 Linux는 시스템 인증서 저장소를, macOS는 System 키체인에 설치된 CA도 자동으로 씁니다. 그 밖의 사내 CA는 **공개 루트를 함께 담은** PEM 묶음을 `SSL_CERT_FILE`로 지정하세요(`SSL_CERT_FILE`은 기본 묶음을 대체합니다). `askdb web`·`askdb sync`를 실행하기 전에 설정합니다.

```bash
cat "$(python3 -c 'import ssl;print(ssl.get_default_verify_paths().openssl_cafile)')" corp-ca.pem > ~/askdb-ca.pem
export SSL_CERT_FILE=~/askdb-ca.pem
```

Windows는 시스템 인증서 저장소를 쓰므로 보통 이 설정이 필요 없습니다.

- 프록시는 지원하지 않습니다. 바깥 접속에 프록시가 필수인 회사에서는 공개 사이트를 수집할 수 없습니다.
- `robots.txt`는 항상 따르며, 읽을 수 없으면 수집하지 않습니다. 쿠키·인증 정보는 보내지 않습니다.
- 비밀값으로 보이는 항목이 있는 주소는 추가하지도 따라가지도 않습니다. 페이지 본문에는 위의 가림 규칙이 그대로 적용되지만, `sites/`의 사본 파일은 가리기 전 원문입니다.

| 한도 | 값 |
|---|---|
| 페이지 | `max_pages` 기본 50, 최대 500 |
| 요청 수 | `2 × max_pages + 5` |
| 응답 하나 / 저장하는 본문 / 전체 | 2 MB / 900 KB / 100 MB |
| 시간 | 연결·읽기 10초, 응답 하나 30초, 사이트 하나 15분 |
| 요청 간격 | 1초 또는 `Crawl-delay`(최대 10초) |
| 페이지당 | 링크 1000개, 표 5개(2~50열, 2~5000행) |
| 기타 | 리디렉션 5회, URL 500자, 경로당 쿼리 20종, 연속 실패 5회 또는 `429`면 중단 |
