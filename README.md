# askdb

내 PC의 자료에 한국어로 질문하세요. 답변의 숫자는 표와 SQL로 검산하고, 분석 기록과 다음 할 일은 위키와 달력에서 이어갈 수 있습니다.

[![최신 릴리즈](https://img.shields.io/github/v/release/doogeol/askdb-analyst?label=release)](https://github.com/doogeol/askdb-analyst/releases/latest)
[![시험](https://github.com/doogeol/askdb-analyst/actions/workflows/test.yml/badge.svg)](https://github.com/doogeol/askdb-analyst/actions/workflows/test.yml)
[![라이선스 MITNC-1.0](https://img.shields.io/badge/license-MITNC--1.0-blue)](LICENSE)

[최신 버전 받기](https://github.com/doogeol/askdb-analyst/releases/latest) · [시작하기](docs/guide/시작하기.md) · [사용 안내](docs/guide/README.md)

## 이런 분께 유용합니다

- 매달 여러 파일을 합쳐 실적을 보고하는 분은 한 번 만든 차트를 대시보드에 고정해 다시 계산할 수 있습니다.
- 긴 기술 문서에서 조건과 예외를 찾는 분은 답변에서 인용한 문단을 열고, 검토한 내용을 위키에 저장할 수 있습니다.
- 분석을 공유하는 분은 받는 사람이 앱을 설치하지 않아도 읽을 수 있는 HTML 파일이나 만료 시간이 있는 링크를 만들 수 있습니다.

![예제 쇼핑몰의 누적 매출과 주문 건수, 월별·고객별 매출을 보여 주는 대시보드](docs/images/00-hero.png)

## 35초로 보는 월간 매출 분석

[예제 쇼핑몰](examples/shop/data)의 10월 매출은 80,000원, 11월은 155,000원입니다. 환불과 취소를 제외한 결제 완료 주문이 2건에서 5건으로 늘었습니다. **근거**를 열면 합산한 표와 SQL을 확인할 수 있습니다.

![질문 입력, 월별 매출 비교, 조회 근거 확인, 위키 저장, 대시보드와 공유 링크 미리보기](docs/images/demo-ask.gif)

[동영상으로 보기 또는 내려받기 WebM](docs/images/demo-ask.webm) · [어두운 화면](docs/images/demo-night.png)

예제 자료로 계산한 결과와 대역 모델의 답변을 사용했습니다. 공유 장면의 주소는 연결되지 않는 예시입니다.

| 대화에서 결론 읽기 | 위키에 분석 남기기 |
|---|---|
| ![두 달의 매출 차이와 계산 기준을 설명하는 답변](docs/images/demo-answer.png) | ![위키에 저장한 매출 분석 노트와 차트](docs/images/demo-saved-note.png) |

## 분석에서 다음 회의까지

월간 매출을 검토했다면 **달력**에서 회의 날짜를 고르고 **포스트잇 추가**를 누르세요. ‘환불을 제외한 주문 수 확인’처럼 할 일을 적으면 같은 메모가 보드에도 나타납니다. 날짜를 해제하면 보드에만 남습니다.

| 달력에서 일정과 대화 시작일 확인 | 포스트잇에서 할 일과 완료 항목 정리 |
|---|---|
| ![프로젝트 기간과 선택한 날짜의 일정, 대화 및 위키 활동을 보여 주는 월간 달력](docs/images/demo-calendar.png) | ![날짜가 있는 메모와 없는 메모를 색상별로 정리한 포스트잇 보드](docs/images/demo-stickies.png) |

일·주·월·년으로 보기를 바꾸거나 여러 프로젝트를 모아 볼 수 있습니다. 날짜별 목록에서 대화나 위키 활동을 누르면 원문이 열립니다. [달력과 포스트잇 사용법](docs/guide/일정-보드.md#달력과-포스트잇)

## 주요 기능

| 작업 | 할 수 있는 일 |
|---|---|
| 빈 프로젝트 | 자료 없이도 **위키**에서 노트와 폴더를 만듭니다. 시작 화면이나 **자료**에서 [저장 위치를 변경](docs/guide/저장-위치와-백업.md#저장-위치-바꾸기와-옮기기)할 수 있습니다. |
| 동기화 중 질문 | 대화·위키·에이전트는 최근 동기화를 마친 자료로 답합니다. 새 자료를 읽는 중에도 질문과 예약 작업을 계속할 수 있습니다. |
| 자료 모으기 | 로컬 폴더, GitHub 저장소, 웹사이트, 올린 파일을 동기화하고 바뀐 자료를 다시 읽습니다. |
| 질문과 검산 | 표 사이의 연결을 추정하고 계산식을 검증한 뒤 읽기 전용 SQL로 계산합니다. 답변 본문을 수정해도 원문과 근거는 보존됩니다. |
| 딥리서치 | 여러 항목을 동시에 조사해 근거와 함께 보고서로 정리합니다. 일시적으로 실패한 항목만 [30초 이상 간격으로 하나씩 최대 3회 재시도](docs/guide/딥리서치-속도.md#일부-항목만-응답이-없을-때)합니다. |
| 필수 시각화 | 대화에서 [고른 종류](docs/guide/자동-시각화.md#필수-시각화-선택)를 모두 표시합니다. 월별 매출을 막대와 선 그래프로 함께 보고, 장치 연동은 시퀀스와 상태도로 검토할 수 있습니다. |
| 보고서 시각화 | 딥리서치에서 [표·차트·그림 18종](docs/guide/딥리서치-속도.md#보고서의-시각화-읽기)을 함께 봅니다. 조사 결과의 수치나 본문 구성을 집계한 차트와 핵심 수치를 HTML과 Word로 저장합니다. |
| 표와 그림 보기 | 표의 행·열과 그림의 크기를 마우스로 조절합니다. 긴 표는 본문과 함께 읽고 [다이어그램과 마인드맵](docs/guide/질문하기.md#긴-표와-그림을-볼-때)은 한 화면에 맞춰 전체 구조를 봅니다. |
| 문서 작성 | [양식 29종](docs/guide/질문하기.md#답변을-문서로-작성하기) 중 하나를 고릅니다. **단일 기능 상세 명세서**는 24개 장에 표와 구성도, 흐름도, 시퀀스도, FSM 상태도를 담습니다. |
| 위키 | [MD·MDX 편집기](docs/guide/위키.md#노트-쓰기와-편집)에서 문단과 표를 보며 고치고, 글자색을 바꾸거나 원문과 나란히 편집합니다. 새 노트는 빈 명세서로 시작할 수 있습니다. |
| 본문 너비 | [대화와 위키의 너비](docs/guide/설정.md#본문-너비-조절)를 함께 또는 따로 조절합니다. |
| 대화와 위키 읽기 | 핵심어·날짜·수치·주의할 내용을 색으로 구분하고 줄과 문단 사이에 여백을 둡니다. [화면 설정](docs/guide/설정.md)에서 강조 강도를 조절할 수 있습니다. |
| 예약 작업 | [아침 메일 요약](docs/guide/에이전트.md#매일-아침-7시에-메일-요약-받기)을 예약해 원하는 대화나 위키 폴더에 저장합니다. 서버가 켜져 있으면 변경이 없어도 지정한 기간의 메일 본문을 요약합니다. 실행 기록에서 본문을 읽은 수와 빠진 이유를 확인합니다. |
| 대시보드 | 답변의 표와 차트를 고정하고 자료가 바뀌면 다시 계산합니다. |
| 공유 | 대화, 노트, 대시보드를 파일로 내보내거나 [공유 링크 화면](docs/images/demo-link.png)에서 만료 시간과 접근 조건을 정합니다. |

## 빠른 시작

1. [릴리즈](https://github.com/doogeol/askdb-analyst/releases/latest)에서 Windows x64, macOS Apple Silicon 또는 Linux x64 패키지를 받아 압축을 풉니다. Windows에서는 `askdb-app.exe`, macOS에서는 `askdb.app`을 엽니다. Linux에서는 실행 파일이 있는 폴더에서 `./askdb web`을 실행합니다.
2. 프로젝트를 만들고 **자료**에서 [예제 폴더](examples/shop/data)를 등록한 뒤 **지금 동기화**를 누릅니다.
3. **설정**에서 AI 연결을 선택하고 전송 범위를 확인합니다. **대화**에 “10월과 11월 매출을 비교하고, 차이가 난 이유를 알려줘”라고 입력합니다.

[소스에서 실행하기](docs/guide/개발자-안내.md) · [명령줄 사용법](docs/guide/명령줄.md)

## AI 연결

모델은 별도로 연결합니다. OpenCode, 호환 API 서버, Claude API, Claude Code, Codex의 준비 방법과 비용·동의 범위는 [AI 연결 안내](docs/guide/AI-연결.md)에서 확인하세요.

## 보안과 개인정보

원본은 읽기 전용으로 다룹니다. 자료 색인과 대화는 이 PC에 저장됩니다. 질문할 때 선택한 AI 연결로 질문, 관련 문서 일부, 조회 결과가 전송될 수 있습니다. 외부 도구나 플러그인을 사용한다면 해당 도구가 받는 정보도 확인하세요.

공유 전에 포함할 자료를 검토하세요. 이미 내려받은 파일은 링크를 꺼도 회수되지 않습니다. 직접 입력한 일정과 포스트잇은 해당 프로젝트의 로컬 백업에 포함되고 공유본에서는 제외됩니다. 활동 통계는 기본 400일 동안 로컬에 보관하며, 설정에서 기록을 끄거나 지울 수 있습니다. [보안과 개인정보 안내](docs/guide/보안과-개인정보.md)

## 문서와 릴리즈

[사용 안내](docs/guide/README.md) · [문제 해결](docs/wiki/Home.md) · [변경 이력](CHANGELOG.md) · [릴리즈 목록](https://github.com/doogeol/askdb-analyst/releases) · [개발자 안내](docs/guide/개발자-안내.md)

## 라이선스

0.8.11부터 [MITNC-1.0](LICENSE)을 적용합니다. 상업적 이용과 수정·재배포를 허용합니다. 다만 [라이선스 제2절](LICENSE#L23)에서 정한 제외 대상에는 권리를 부여하지 않습니다. 재배포할 때는 저작권·허가 고지와 제2절을 유지하세요.

기존 배포본과 제3자 구성 요소는 각자의 라이선스를 따릅니다. [저작권 고지](NOTICE) · [라이선스 원문 출처](https://github.com/the-shop/mitnc)

## English summary

askdb runs on your PC. Ask questions about local files, inspect the read-only SQL and sources behind an answer, and save the results to a wiki or dashboard. Track deadlines, dated notes and conversation history in a project calendar. Your chosen AI connection may receive questions, relevant excerpts and query results. [Download the latest release](https://github.com/doogeol/askdb-analyst/releases/latest).
