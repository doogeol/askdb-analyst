# askdb 위키

> 요약: askdb가 무엇인지, 내 역할에 맞는 페이지를 어떤 순서로 읽으면 되는지 안내합니다. 처음이면 [시작하기](시작하기)부터 보세요.

마지막 확인 버전: 0.8.14.11

## askdb는

- 폴더, GitHub 저장소, 웹사이트, 올린 파일을 내 PC의 DuckDB 파일(웨어하우스) 하나에 모읍니다.
- 한국어로 물으면 모델이 SQL을 만들고, askdb가 전체 행을 계산한 표·차트와 근거(읽은 표, 문서 조각, SQL)로 답합니다.
- 0.8.9에는 일반 대화, 딥리서치, 외부 도구(MCP), 파일 트리 대시보드, 문서 속 그림과 표가 있습니다([릴리즈 노트](릴리즈-노트)).
- 내 PC에서 돕니다. 밖으로 나가는 것은 질문, 관련 문서 조각, 조회 결과이고, 고른 AI 연결의 모델로만 갑니다.

<img src="https://raw.githubusercontent.com/doogeol/askdb-analyst/main/docs/images/00-hero.png" width="760" alt="월별 매출을 물으면 표와 차트로 답하는 askdb 대화 화면">

*예제 데이터와 대역(가짜) 모델로 찍은 실제 화면입니다.*

## 내 역할로 찾기

| 나는 | 이 순서로 읽으세요 | 얻는 것 |
|---|---|---|
| 처음 쓰는 분 | [시작하기](시작하기) → [질문 잘하는 법](질문-잘하는-법) → [이럴 때 이렇게](이럴-때-이렇게) | 설치, 첫 질문, 자주 하는 일 |
| 관리자 (설치·배포 담당) | [시작하기](시작하기) → [AI 연결](AI-연결) → [저장 위치·백업·복원](저장-위치-백업-복원) → [환경 변수와 네트워크](환경-변수와-네트워크) → [문제 해결](문제-해결) | 연결 방식, 데이터 위치, 프록시·인증서, 막힐 때 |
| 보안 담당 | [보안과 개인정보](보안과-개인정보) → [답이 만들어지는 과정](답이-만들어지는-과정) → [AI 연결](AI-연결) → [알려진 제한과 미확인](알려진-제한과-미확인) | 무엇이 어디로 가는지, 여는 포트, 끄는 스위치, 확인 범위 |
| 개발자 | [개발자 안내](개발자-안내) → [명령줄 참고](명령줄-참고) → [파일과 폴더 구조](파일과-폴더-구조) → [설정 참고](설정-참고) | 구조, 소스 지도, 시험, 명령과 파일 |

## 어디서부터

처음 쓰는 분은 아래 순서를 권합니다. 왼쪽 목록(사이드바)도 같은 순서입니다.

| 순서 | 페이지 | 이것을 하면 |
|---|---|---|
| 1 | [시작하기](시작하기) | 예제 데이터로 10분 안에 첫 답과 근거를 봅니다 |
| 2 | [자료 종류별 안내](자료-종류별-안내) | 내 폴더·저장소·웹사이트를 자료로 넣습니다 |
| 3 | [동기화와 자동 동기화](동기화와-자동-동기화) | 자료가 바뀌면 다시 읽게 합니다 |
| 4 | [질문 잘하는 법](질문-잘하는-법) | 범위를 좁히고, 근거를 읽고, 틀린 답을 정정합니다 |
| 5 | [AI 연결](AI-연결) | 내 환경에 맞는 연결 방식을 고릅니다 |
| 6 | [위키 사용법](위키-사용법) · [대시보드](대시보드) · [공유와 내보내기](공유와-내보내기) | 규칙을 남기고, 숫자를 모아 보고, 나눕니다 |
| 7 | [에이전트](에이전트) | 예약 작업과 다른 PC와의 주고받기를 켭니다(선택) |
| 8 | [저장 위치·백업·복원](저장-위치-백업-복원) | 데이터를 지키고 다른 PC로 옮깁니다 |

막히면 [문제 해결](문제-해결)과 [자주 묻는 질문](자주-묻는-질문)을 보세요.

## 받기

- 최신 릴리즈: [GitHub 릴리즈 페이지](https://github.com/doogeol/askdb-analyst/releases/latest)
- 운영체제별 파일과 설치: [시작하기](시작하기#1-받기)
- 버전별 바뀐 것: [릴리즈 노트](릴리즈-노트)

## 확인 범위

업무 PC에서 확인한 것은 0.6.0의 연결과 답 하나뿐입니다(2026-12-11). 0.7.x부터 0.8.10까지의 기능은 개발 PC(macOS)의 자동 시험, GitHub Actions의 시험, 합성·가짜 자료로만 확인했습니다. 자세한 표는 [알려진 제한과 미확인](알려진-제한과-미확인)에 있습니다.

## 다음 단계

- 설치하고 첫 질문 하기: [시작하기](시작하기)
- 무엇이 밖으로 나가는지 먼저 보기: [보안과 개인정보](보안과-개인정보)
- 낯선 말 찾기: [용어집](용어집)

## English

askdb collects folders, GitHub repositories, websites and uploaded files into one DuckDB file (the warehouse) on your own PC.
You ask in Korean; the model writes SQL, askdb runs it read-only over all rows, and the answer shows tables, charts and its evidence (tables read, document passages, SQL).
Only the question, related passages and query results leave the PC, and only to the AI connection you choose.

- Start here: [시작하기 (getting started)](시작하기), then [질문 잘하는 법 (asking well)](질문-잘하는-법).
- Data handling and what is sent where: [보안과 개인정보 (security and privacy)](보안과-개인정보).
- Download: [latest release](https://github.com/doogeol/askdb-analyst/releases/latest). License: MITNC-1.0.
- Verified on a real work PC: only version 0.6.0 connecting and answering once (2026-12-11). Everything newer was tested on a macOS development PC, in CI, and with synthetic data.
- The wiki is written in Korean; page names are Korean.
