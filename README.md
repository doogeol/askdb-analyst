# askdb

> 내 PC의 자료를 한곳에 모아, 한국어 질문에 SQL로 직접 계산한 표·차트와 근거로 답하는 개인용 AI 분석 도구입니다.

[![최신 릴리즈](https://img.shields.io/github/v/release/doogeol/askdb-analyst?label=release)](https://github.com/doogeol/askdb-analyst/releases/latest)
![버전](https://img.shields.io/badge/version-0.8.10.7-blue)
[![라이선스: Apache-2.0](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)
![지원 운영체제: Windows, macOS, Linux](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-informational)
[![시험](https://github.com/doogeol/askdb-analyst/actions/workflows/test.yml/badge.svg)](https://github.com/doogeol/askdb-analyst/actions/workflows/test.yml)

<img src="docs/images/00-hero.png" width="860" alt="월별 매출을 물으면 표와 막대 차트로 답하는 askdb 대화 화면">

*예제 데이터와 대역(가짜) 모델로 찍은 실제 화면입니다(0.8.2 화면).*

폴더, GitHub 저장소, 웹사이트, 올린 파일을 DuckDB 데이터베이스 하나(웨어하우스)에 모읍니다. 질문하면 AI 연결의 모델이 읽기 전용 SQL을 만들어 전체 행을 계산하고, 답 아래에 읽은 표·문서 조각·SQL을 근거로 보여 줍니다. 프로그램은 내 PC에서 돌고, 원본 파일은 읽기만 합니다.

## 핵심

- 계산해서 답합니다. 합계·건수·평균은 모델의 짐작이 아니라 데이터베이스가 셉니다. 여러 자료는 한 데이터베이스 안에서 JOIN합니다.
- 근거가 보입니다. 답마다 **근거**에서 읽은 표, 문서 조각(`[1]` 번호), 최종 SQL을 확인합니다. 틀리면 **정정**으로 기준을 남깁니다.
- 읽기만 합니다. 원본 파일을 바꾸지 않고, 저장소에 push하지 않으며, 조회는 `SELECT` 한 문장만 실행합니다.
- 무엇이 나가는지 밝힙니다. 질문, 관련 문서 조각, 조회 결과가 고른 AI 연결로 갑니다. 기능별 전송 표가 [보안과 개인정보](docs/guide/보안과-개인정보.md)에 있습니다.
- 무료 오픈소스입니다(Apache-2.0). AI 서비스 사용료는 따로입니다.

## 30초에 보는 askdb

저장소에 들어 있는 예제 쇼핑몰 자료(`examples/shop/data`)로 물으면 이렇게 답합니다.

| 이렇게 물으면 | 돌아오는 것 |
|---|---|
| 월별 매출을 차트로 보여줘 | 2026-10 `80000`, 2026-11 `155000`의 표와 막대 차트. 근거에는 읽은 주문 표와 SQL |
| 2026년 11월 3일 하루 매출은? | `40000`. 정책 문서(`policy.md`)의 규칙대로 환불 1건은 빠집니다 |
| 가입 채널별 총 매출을 알려줘 | ads `90000`, search `85000`, referral `60000`. 주문 표와 고객 표를 이어서 계산합니다 |

답의 글은 모델마다 다르지만 숫자는 SQL이 계산하므로 같아야 합니다. 직접 해 보는 길은 [시작하기](docs/guide/시작하기.md)에 있습니다.

<img src="docs/images/demo-ask.gif" width="800" alt="질문을 입력하면 표와 차트, 근거가 붙은 답이 나오는 애니메이션">

*질문 → 표와 차트 → 근거. 예제 데이터와 대역 모델로 찍은 실제 화면입니다.*

## 빠른 시작

1. 내려받기: [최신 릴리즈](https://github.com/doogeol/askdb-analyst/releases/latest)에서 운영체제에 맞는 파일을 받아 압축을 풉니다.

   | 운영체제 | 파일 | 실행 |
   |---|---|---|
   | Windows x64 | `askdb-<버전>-windows-x64.zip` (약 220MB) | `askdb.exe`, 창으로 쓰려면 `askdb-app.exe`. 서명이 없어 SmartScreen이 막으면 `추가 정보` → `실행` |
   | macOS (Apple Silicon) | `askdb-<버전>-macos-arm64.zip` (약 400MB) | `askdb.app` 또는 `askdb` 폴더. 처음 한 번 `xattr -dr com.apple.quarantine <폴더>` |
   | Linux x64 | `askdb-<버전>-linux-x64.zip`, `askdb-<버전>-linux-x86_64.tar.gz` | `askdb web` (glibc 2.31 이상) |

2. 자료 추가: 화면이 열리면 프로젝트를 만들고 **자료 추가**에서 폴더를 고른 뒤 **지금 동기화**를 누릅니다.
3. 질문: **설정 › AI 연결**에서 연결 방식을 고르고(0.8.4부터 **연결 테스트**는 선택), **대화**에서 묻습니다.

소스에서 실행하려면(Python 3.11 이상, Git):

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/askdb init projects/shop
.venv/bin/askdb add projects/shop examples/shop/data --name shop
.venv/bin/askdb sync projects/shop
.venv/bin/askdb ask projects/shop "월별 매출을 차트로 보여줘"
.venv/bin/askdb web
```

Windows PowerShell은 `py -3.12 -m venv .venv`, `.venv\Scripts\pip install -e .`, `.venv\Scripts\askdb web`입니다. 선택 패키지(`.[docs]`, `.[mail]`, `.[desktop]`, `.[semantic]`)는 [시작하기](docs/guide/시작하기.md)에 있습니다.

## 왜 askdb인가

다른 방법도 각자 잘하는 일이 있습니다. askdb가 맞는 경우와 아닌 경우를 함께 적습니다.

| | askdb | 일반 채팅 AI에 파일 붙이기 | BI 도구 | 직접 스크립트 |
|---|---|---|---|---|
| 합계·건수 | 데이터베이스가 전체 행을 계산 | 모델이 읽은 범위에서 답함 | 정확함 | 정확함 |
| 묻는 방법 | 한국어 질문 | 한국어 질문 | 대시보드를 미리 만들어야 함 | 코드를 써야 함 |
| 근거 확인 | 읽은 표·문서·SQL을 답 아래에서 | 보통 어렵습니다 | 계산식을 열어 봄 | 코드 자체가 근거 |
| 문서·코드·위키 | 낱말 검색과 의미 검색으로 함께 | 붙인 파일만 | 보통 다루지 않음 | 직접 구현 |
| 자료가 있는 곳 | 내 PC (질문·조각·결과만 AI 연결로) | 서비스로 올림 | 서버나 클라우드 | 내 PC |
| 약한 점 | 모델이 만든 SQL이 틀릴 수 있어 근거 확인이 필요. 여러 사람이 함께 쓰는 서버용이 아님 | 큰 표를 다 읽지 못함 | 처음 만드는 데 손이 많이 감 | 질문마다 새로 짜야 함 |

## 어떻게 동작하나

```mermaid
flowchart LR
    S["자료<br/>폴더·저장소·웹사이트·파일"] -->|"동기화 (원본은 읽기만)"| W[("웨어하우스<br/>DuckDB")]
    W --> I["검색 색인<br/>낱말 검색 + 의미 검색"]
    Q["질문"] --> M["AI 연결의 모델"]
    I -->|"관련 문서 조각"| M
    M -->|"조회 도구: 읽기 전용 SQL"| W
    M --> A["답: 표·차트 + 근거"]
```

*그림: 자료는 동기화로 웨어하우스에 들어가고, 모델은 읽기 전용 조회 도구로 계산한 결과로 답합니다.*

질문 한 번의 순서, 동기화와 교체 과정, 저장 위치 구조는 [답이 만들어지는 과정](docs/wiki/답이-만들어지는-과정.md)과 [파일과 폴더 구조](docs/wiki/파일과-폴더-구조.md)에 그림으로 있습니다.

## 기능

상태: 사용 가능 = 이 버전에 들어 있고 자동 시험을 통과함, 베타 = 들어 있지만 실제 파일이나 실제 프로그램으로는 확인하지 못하고 합성 파일·대역 프로그램으로만 시험함, 예정 = 아직 없음. 업무 PC에서 확인한 범위는 아래 [확인 범위](#확인-범위)에 있습니다.

| 기능 | 설명 | 상태 |
|---|---|---|
| 자료 모으기 | 폴더, GitHub 저장소(모든 브랜치와 이력), 웹사이트, 파일·zip 올리기 | 사용 가능 |
| 바뀐 것만 읽는 동기화 | 내용이 같은 파일은 다시 읽지 않습니다. 자동 동기화, 동기화 중에도 질문 | 사용 가능 |
| 계산해서 답하기 | SQL로 계산한 표와 차트, 근거 패널, 정정, 이어서 물어보기 | 사용 가능 |
| 의미 검색 | 같은 낱말이 없어도 뜻이 비슷한 조각을 찾습니다(이 PC 안에서 계산) | 사용 가능 |
| 글자 인식 | 그림과 스캔 PDF 속 글자를 검색에 넣습니다 | 사용 가능 |
| 그림 읽기 | 문서 속 그림을 모델에 보내 뜻을 받습니다(기본 꺼짐, 전송 동의) | 베타 |
| 스펙 PDF 질문과 답 검사 | 절·쪽·레지스터 단위로 읽고 답 문장을 원문과 대조합니다 | 베타 |
| Outlook 메일 | `.msg` `.eml` 읽기, `.pst` `.ost` 등록과 바뀐 메일만 읽기 | `.msg` `.eml` 사용 가능, `.pst` `.ost` 베타 |
| 위키 | 자료에서 용어·규칙 문서 만들기, 노트 편집(자동 저장, 이전 버전, `[[링크]]`), **AI에게 시키기** | 사용 가능 |
| 대시보드 | 차트·표를 고정하면 자료가 바뀔 때 다시 계산합니다. 예약 보고서 | 사용 가능 |
| 공유와 내보내기 | 엑셀·파워포인트·PDF, HTML 파일 하나, 이 PC가 여는 공유 링크(기본 꺼짐) | 사용 가능 |
| 사이드바 정리 | 대화·위키 여러 개 선택, 끌어 놓기, 정렬, **AI로 정리하기** | 사용 가능 |
| 데스크톱 앱 | Windows·macOS 전용 창, 내 리눅스 계정의 askdb에 ssh로 연결 | 이 PC 사용 가능, 서버 연결 베타 |
| 저장 위치·백업 | 위치 바꾸기와 옮기기, 자동 백업, 다른 PC로 내보내기 | 사용 가능 |
| 에이전트 메뉴 | 예약 작업(위키 정리·질문·구독 요약·백과사전), 다른 PC와 공유·구독, 중계 서버(공유와 중계는 기본 꺼짐) | 베타 |
| 답 방식 | 질문·노트마다 자동(기본)·가벼운·보통·깊은. 깊은은 보조 일꾼 최대 3명이 나눠 조사하고 점검한 뒤 답 하나를 씁니다 ([설명](docs/release-notes-0.8.10.md#답-방식과-보조-일꾼)) | 베타 |
| 병렬 일꾼 | 지식 정리 작업, 딥리서치, 긴 노트 쓰기를 여러 일꾼이 나눠 동시에 합니다. 호출이 늘고 조직의 요청 한도에 더 빨리 닿을 수 있습니다 | 베타 |
| 프로그램 이름 변경 | 이름을 damoa로 바꿀 계획입니다(약속이 아닙니다) | 예정 |

### 다른 PC와 공유

`에이전트 › 나의 작업 공유하기`에서 노트·보고서를 묶어 같은 네트워크의 다른 PC에 보여 줄 수 있습니다. 기본은 꺼져 있습니다. 초대 코드를 보내고, 확인 숫자를 비교한 뒤 직접 승인해야 연결됩니다. 구독으로 가져간 사본은 되돌릴 수 없습니다. 실제 PC 두 대로는 확인하지 않았습니다. 자세한 것은 [에이전트 메뉴 릴리즈 설명](docs/release-notes-0.8.10.md#에이전트-메뉴)을 보세요.

### 중계 서버(선택)

PC가 서로 꺼져 있어도 주고받으려면 한 PC를 중계 서버로 씁니다(설정의 `중계 서버 모드` 또는 `askdb hub serve`). 내용은 받는 PC만 열 수 있고, 운영자는 누가 누구와 얼마나 주고받는지만 봅니다. 서비스와 방화벽은 관리자가 직접 설정합니다. [에이전트 메뉴 릴리즈 설명](docs/release-notes-0.8.10.md#에이전트-메뉴)와 [중계 서버 운영 안내](docs/hub-operations.md)를 보세요.

버전마다 들어온 기능은 [CHANGELOG](CHANGELOG.md)와 [안내 목차](docs/guide/README.md#기능과-도착-버전)에 있습니다.

## 0.8.5 이후 더해진 것

| 버전 | 기능 | 내용 |
|---|---|---|
| 0.8.5 | 빠른 답과 여러 연결 | 답 방식(빠른 답·보통·자세히), 여러 AI 연결과 동시 실행, 설정 폴더와 설정 백업, 다른 PC에서 열기 ([설명](docs/release-notes-0.8.5.md)) |
| 0.8.6 | 화면과 검색 | 본문 너비, 사이드바 이름 구분과 접기, 중요 키워드 색, 의미 검색 색인 관리와 계산 장치, 자동 동기화 일정, 질문 하나에 사진 20장 ([설명](docs/release-notes-0.8.6.md)) |
| 0.8.7 | 그림·글·읽기 | 문서 속 그림과 표, 답 아래 관련 그림, 긴 대화·긴 답, 위키 노트 크기 한도 없음, JavaScript로 그리는 페이지와 실시간 웹 도구, Outlook 파일 ([설명](docs/release-notes-0.8.7.md)) |
| 0.8.8 | 대시보드와 내보내기 | 대시보드 트리, 답의 개체마다 대시보드에 고정, 대시보드 안의 웹 앱, 그림 모양 한 벌, 시각화, 공유 파일이 화면과 같게 ([설명](docs/release-notes-0.8.8.md)) |
| 0.8.9 | 도구와 문서 | 일반 대화, 답의 한국어 점검, 깊이 조사, 자동 정리, 외부 도구(MCP)와 스킬([설명](docs/external-tools.md)), 안내 문서 정리 ([설명](docs/release-notes-0.8.9.md)) |
| 0.8.10.7 | Outlook 메일 적재 | 일반 PST를 건너뛰던 오류를 고쳤습니다. 자료별로 폴더와 기간을 고르고 적재된 메일 수와 제외 이유를 확인합니다 ([설명](docs/release-notes-0.8.10.7.md)) |
| 0.8.10.6 | 폴더·파일 선택과 Outlook 동기화 | 자료 추가 화면 안에서 경로를 고릅니다. Windows 클래식 Outlook에서 열어 둔 PST·OST 파일은 파일별로 동기화할 수 있습니다 ([설명](docs/release-notes-0.8.10.6.md)) |
| 0.8.10.5 | 앱 연결 모델·재시도 | 앱 연결의 모델을 목록(네 별칭)과 직접 입력으로 고르고 대화마다 바꿀 수 있으며, 일시적 오류는 자동으로 다시 시도합니다(0.8.10.4는 건너뜀). 업무 PC에서는 확인하지 못했습니다 ([설명](docs/release-notes-0.8.10.5.md)) |
| 0.8.10.3 | 앱 연결 도구 판정 | 플러그인 도구 호출 때문에 질문이 멈추던 문제를 고쳤습니다. 거절된 호출은 넘어가고 실제로 실행된 경우만 멈춥니다. 업무 PC에서는 확인하지 못했습니다 ([설명](docs/release-notes-0.8.10.3.md)) |
| 0.8.10.2 | 앱 연결 테스트 | 연결 테스트의 제한 확인이 플러그인 때문에 실패하던 문제를 고쳤습니다. 플러그인은 보지 않습니다. 업무 PC에서는 확인하지 못했습니다 ([설명](docs/release-notes-0.8.10.2.md)) |
| 0.8.10.1 | 앱 연결 로그인 | 앱 연결 실행에서 `--restricted`를 빼서 본인 설정에 있는 로그인으로도 실행됩니다. 업무 PC에서는 확인하지 못했습니다 ([설명](docs/release-notes-0.8.10.1.md)) |
| 0.8.10 | 한도·일꾼·위키·에이전트 | 기본 제한 없음과 예상 시간, 대화 세션 유지, 답 방식과 보조 일꾼, 알아서 다하기, 노트 대화, 칸반·타임라인, 대시보드 자유 배치, 파형 그림, 다듬은 파워포인트, 공유 방식 선택(개인 IP·테일스케일·일반 오픈 공유), 에이전트 메뉴, 위키에 보내기와 AI 작업의 백그라운드 실행. 업무 PC에서는 확인하지 못했습니다 ([설명](docs/release-notes-0.8.10.md)) |

자세한 설명: [0.8.5 이후 더해진 내용](docs/changes-since-0.8.4.md)

## 읽을 수 있는 자료

| 자료 | 읽는 것 | 필요한 것 |
|---|---|---|
| 표 | `.csv` `.tsv` `.json` `.jsonl` `.ndjson` `.parquet` `.xlsx`, SQLite | 없음 |
| 문서 | `.docx` `.pptx` `.hwpx`, `.pdf` `.hwp`, PDF 변환기가 만든 `.html` | 소스 설치에서 `.pdf` `.hwp`는 `.[docs]` (실행 파일에는 포함) |
| 코드·글 | 소스 코드, 설정 파일, 확장자 없는 UTF-8 글(파일 하나 1MB까지) | 없음 |
| 메일 | `.msg` `.eml`(첨부는 이름만), `.pst` `.ost` | 소스 설치에서 `.pst` `.ost`는 `.[mail]` |
| 그림·동영상 | 그림 목록과 글자 인식, 원본 그대로 보기 | 글자 인식은 Windows 내장 기능 또는 Tesseract |
| GitHub 저장소 | 모든 브랜치, 전체 이력, 코드 | 비공개 저장소는 이 PC의 git 인증 |
| 웹사이트 | 같은 호스트의 페이지 본문과 표(`robots.txt` 준수, 기본 50쪽) | 로그인 사이트는 안 됨. JavaScript로 그리는 사이트는 자료마다 동의해 켜면 읽음 |

자세한 형식과 한도: [자료 추가와 동기화](docs/guide/자료-추가와-동기화.md)

## AI 연결

askdb는 모델을 내장하지 않습니다. 아래 다섯 가지 가운데 하나를 고릅니다. 설정에서 자동 전환을 켠 경우(기본 꺼짐)를 빼면, 한 연결이 실패해도 다른 연결로 넘어가지 않습니다.

| 종류 | 연결하는 법 | 참고 |
|---|---|---|
| OpenCode | 이 PC에 OpenCode 2 이상이 있으면 저절로 고릅니다 | OpenCode에 연결해 둔 모델을 씁니다. askdb 조회 도구만 쓰도록 매번 제한 설정을 만듭니다 |
| 직접 연결 | **설정 › AI 연결**에 OpenAI 호환 서버의 주소와 API 키 | 호출은 OpenCode가 합니다(설치 필요). 키는 `vault.json`에만, 주소마다 전송 동의 |
| Claude API | `ant auth login` 또는 `ANTHROPIC_API_KEY`, 그다음 `askdb settings --backend claude_api` | askdb가 직접 호출합니다. 기본 모델 `claude-opus-5-5` |
| Claude Code (앱 연결) | 본인 계정으로 로그인한 `claude` 명령줄 도구, 화면에서 전송 동의 | Claude Code 2.1.259 이상. 실제 답은 아직 받아 보지 못했습니다 |
| Codex (앱 연결) | `codex login`, 화면에서 전송 동의 | Codex 0.174 이상. askdb 도구만 남기고 실행합니다 |

연결 방법과 문제 해결: [AI 연결](docs/guide/AI-연결.md)

## 보안과 개인정보

```mermaid
flowchart LR
    subgraph PC["내 PC"]
        R["원본 자료"] --> W[("웨어하우스")]
        W --> X["askdb"]
    end
    X -->|"질문·문서 조각·조회 결과"| AI["고른 AI 연결"]
    X -.->|"그림 읽기를 켰을 때만: 그림"| AI
    X -.->|"자료를 받을 때: 읽기 요청만"| G["git 저장소·웹사이트"]
    X -.->|"공유 링크를 켰을 때만"| L["같은 네트워크의 사람"]
```

*그림: 기본으로 밖에 나가는 것은 AI 연결로 가는 질문, 문서 조각, 조회 결과입니다. 점선은 켜거나 쓸 때만 생기는 통신입니다.*

- 웹 화면은 `127.0.0.1`에서만 열립니다. 공유 링크를 켜면(기본 꺼짐) 사설 주소 하나의 `8780` 포트를 엽니다.
- 조회는 `SELECT` 한 문장, 읽기 전용, 파일·네트워크 차단, 30초 제한입니다. 모델에 가는 결과는 1000행·약 60KB까지입니다.
- `.env`·키 파일은 읽지 않고, 문서 속 비밀값 패턴은 `[REDACTED]`로 가립니다. 패턴 기반이라 완전하지 않습니다.
- API 키는 설정 폴더의 `vault.json`(본인만 읽기)에만 두고, 프로젝트·백업·로그에 넣지 않습니다.
- 대화(`chats/`), 올린 파일, 백업은 암호화하지 않습니다. 저장 위치의 권한과 디스크 암호화를 확인하세요.
- 의미 검색과 글자 인식은 이 PC 안에서 계산합니다.
- 다른 PC와의 공유는 기본 꺼짐입니다. 승인한 PC에 허락한 묶음만 가린 상태로 나가고, 받은 글은 지시가 아니라 자료로만 다룹니다([에이전트 메뉴](docs/release-notes-0.8.10.md#에이전트-메뉴)). `공유 켜기`나 중계 서버를 켤 때만 다른 PC용 포트가 따로 열립니다.

보안 검토용 상세(위협 모델, 데이터 흐름 표, 제3자 구성 요소): [보안과 개인정보](docs/wiki/보안과-개인정보.md)

## 요구 사항

| 항목 | 내용 |
|---|---|
| 운영체제 | Windows 10·11 x64, macOS(Apple Silicon), Linux x64(glibc 2.31 이상) |
| 소스 설치 | Python 3.11 이상, Git |
| 데스크톱 앱 창 | Windows는 Edge WebView2 런타임, macOS는 내장 WebKit |
| AI 연결 | 위 다섯 가지 가운데 하나(질문할 때만 필요). 동기화와 SQL은 AI 없이 됩니다 |
| 인터넷 | AI 연결, 저장소·웹사이트 받기, 실시간 웹 읽기에만 |

## 확인 범위

업무 PC에서 확인한 것은 0.6.0의 연결과 답 하나뿐입니다. 0.7.0 이후의 기능은 개발 PC(macOS)의 자동 시험, GitHub Actions의 Ubuntu·Windows·macOS 시험, 합성·가짜 자료로만 확인했습니다. 항목별 목록은 [알려진 제한과 미확인](docs/wiki/알려진-제한과-미확인.md)에 있습니다.

<details>
<summary>화면 더 보기 (0.8.2 화면)</summary>

<img src="docs/images/01-chat-answer.png" width="860" alt="월별 매출 질문에 표, 막대 차트, 근거 패널(읽은 표, 정책 문서 1-5행, SQL)이 붙은 답">

*근거 패널이 붙은 답.*

<img src="docs/images/04-wiki-page.png" width="860" alt="지표 정의 표가 있는 위키 문서 읽기 화면">

*표가 있는 위키 문서.*

<img src="docs/images/05-dashboard.png" width="860" alt="고정한 월별 매출 차트와 채널별 신규 고객 표가 있는 대시보드">

*대시보드. 고정한 차트와 표는 자료가 바뀌면 다시 계산합니다.*

<img src="docs/images/06-diff-side-by-side.png" width="860" alt="한 커밋의 변경을 나란히 보여 주는 diff 화면, 바뀐 글자까지 표시">

*나란히 보는 diff.*

모든 사진은 예제 데이터와 대역 모델로 실제 askdb를 실행해 찍었습니다. 다시 찍을 목록은 [images-todo.md](docs/images-todo.md)에 있습니다.

</details>

## 문서

| 문서 | 내용 |
|---|---|
| [사용 안내](docs/guide/README.md) | 시작하기부터 명령줄까지 주제별 안내 14편 |
| [위키 원고](docs/wiki/Home.md) | GitHub 위키에 올릴 설명서(역할별 안내, 참고, 문제 해결) |
| [CHANGELOG](CHANGELOG.md) · [릴리즈 노트](docs/release-notes-0.8.10.md) | 버전별 변경 |
| [개발자 안내](docs/guide/개발자-안내.md) · [STYLE](docs/STYLE.md) · [RELEASING](docs/RELEASING.md) | 구조, 시험, 문서 규칙, 릴리즈 절차 |

## 라이선스

[Apache License 2.0](LICENSE)입니다. 개인과 조직, 영리 목적을 포함해 누구나 쓰고 고치고 배포할 수 있으며, 저작권과 라이선스 고지([NOTICE](NOTICE))를 유지해야 합니다. 함께 들어 있는 제3자 구성 요소(의미 검색 모델, Outlook 파일을 읽는 라이브러리 등)는 각자의 라이선스를 따르고, 고지문은 앱의 **설정 › 화면 › 오픈 소스 라이선스**에 있습니다. 보증은 없습니다.

## English summary

askdb is a personal AI data analyst that runs on your own PC. Point it at folders, GitHub repositories, websites or uploaded files; it copies tables into a local DuckDB warehouse and indexes documents for keyword and semantic search (computed locally). When you ask a question in Korean, the AI connection you choose writes read-only SQL, askdb runs it over all rows, and the answer comes with tables, charts and its evidence: the tables read, the document chunks cited and the final SQL.

- Original files are only read; repositories are never pushed; queries are single `SELECT` statements with time and row limits.
- What leaves the PC: your question, related document chunks and query results go to the AI connection you selected (OpenCode, a server with a compatible chat API, an API, or a command-line AI app you are logged in to). Picture reading and share links are off by default.
- Secrets: key files are skipped, secret patterns in text are masked (pattern-based, not perfect), API keys live only in a per-user `vault.json`.
- Downloads: Windows x64, macOS (Apple Silicon) and Linux x64 builds on the releases page; or install from source with Python 3.11+.
- Status: 0.8.10. Only version 0.6.0 has been checked on the owner's real work PC; later features are covered by automated tests and synthetic data.
- Docs are in Korean: start with [docs/guide](docs/guide/README.md). License: Apache-2.0.
