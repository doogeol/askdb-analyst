# 0.8.5 통합 때 문서에 더할 것

이 문서는 문서 담당자용 작업 목록입니다. README와 `docs/guide/`, `docs/wiki/`는 **이 브랜치(0.8.4)에 실제로 있는 기능만** 설명합니다. 아래 브랜치들은 아직 합쳐지지 않았으므로, 합친 뒤에 표의 "더할 곳"에 내용을 옮기고 그 줄을 지웁니다.

각 브랜치에는 자기 README 문장과 릴리즈 노트 초안이 있는 경우가 많습니다. 옮길 때는 [STYLE.md](STYLE.md)의 용어와 페이지 틀에 맞추고, 업무 PC에서 확인하지 않은 것은 "확인하지 못한 것"에 적습니다.

| 브랜치 | 한 줄 요약 (브랜치의 커밋 기준) | 더할 곳 |
|---|---|---|
| `storage-prefs` | 설정 백업과 가져오기 화면 | guide/저장 위치와 백업, wiki/저장-위치-백업-복원 |
| `sync-skip` | 크기·수정 시각으로 바뀌지 않은 파일을 건너뛰는 더 빠른 동기화 | guide/자료 추가와 동기화, wiki/동기화와-자동-동기화 |
| `sync-schedule` | 자동 동기화 시간표 선택지 늘림(2–12시간, 평일, 허용 시간대, 따라잡기) | guide/자료 추가와 동기화, wiki/동기화와-자동-동기화 |
| `live-js` | 실시간 웹 읽기가 PC의 Edge/Chrome으로 JavaScript 페이지를 읽음, 사이트 검색 | guide/자료 추가와 동기화, wiki/자료-종류별-안내 |
| `port-ip` | 포트 충돌 피하기, PC의 실제 IP:포트로 열기 | guide/설정, wiki/설정-참고 |
| `app-fit` | 대화 안 HTML 앱의 틀 크기를 앱에 맞춤 | guide/질문하기 |
| `dash-objects` | 답의 개체(표·차트·다이어그램)마다 대시보드에 고정 | guide/대시보드, wiki/대시보드 |
| `dash-apps` | 대시보드의 웹 앱 카드 | guide/대시보드, wiki/대시보드 |
| `faithful-export` | 공유·내보내기 파일이 화면과 같은 모양(표·차트·다이어그램·앱) | guide/공유와 내보내기, wiki/공유와-내보내기 |
| `native-pick` | 운영체제의 폴더·파일 선택 창(`폴더 선택…`, `파일 선택…`) | guide/자료 추가와 동기화, wiki/시작하기 |
| `diagram-look` | 차트와 다이어그램의 한 가지 모양 | guide/질문하기 |
| `default-visuals` | 순서 다이어그램(sequence) 전체 그리기 등 기본 시각화 | guide/질문하기 |
| `plain-chat` | 자료 없이 묻는 `일반 대화` 모드 | guide/질문하기, wiki/질문-잘하는-법, wiki/보안과-개인정보(전송 표) |
| `embed-ui` | AI 검색 색인(의미 검색) 화면, `askdb embed` | guide/의미 검색, wiki/의미-검색, wiki/명령줄-참고 |
| `multi-llm` | 여러 AI 연결을 함께 쓰기, 최대 20개 동시 실행 | guide/AI 연결, wiki/AI-연결 |
| `long-context` | askdb 자체 길이 제한 없앰(이전 답 전체 전송) | guide/보안과 개인정보(전송량), wiki/보안과-개인정보 |
| `wiki-size` | 위키 노트 크기 제한 없앰 | guide/위키, wiki/위키-사용법 |
| `db-images` | 문서 속 그림과 표를 데이터베이스에 | guide/자료 추가와 동기화, wiki/자료-종류별-안내 |
| `ext-tools` | 외부 도구(MCP) 연결, 동의와 철회 | guide/AI 연결, guide/보안과 개인정보 |
| `pst-open` | 큰 Outlook 데이터 파일의 폴더·기간 고르기 | guide/자료 추가와 동기화, wiki/자료-종류별-안내 |
| `img-stuck` | `설정 › 그림 읽기` 카드의 상태와 이유, 그림 1장 읽어 보기 | guide/설정, wiki/문제-해결 |
| `no-company-word` | 화면 글에서 '회사'라는 말을 뺌 | 화면 글이 바뀌므로 문서의 굵은 화면 이름을 다시 맞추기(`tests/test_docs.py`가 알려 줌) |
| `fast-answers` | 더 빠른 답(자료 지도 안내, 시간 기록) | guide/질문하기, wiki/질문-잘하는-법 |

## 합친 뒤 할 일

1. 표의 "더할 곳"에 내용을 옮깁니다. 화면 이름은 굵게, 실제 화면 글과 똑같이 적습니다.
2. README의 기능 표에서 그 기능의 상태를 `사용 가능`으로 적습니다(합치기 전에는 README에 넣지 않습니다).
3. 각 문서의 "마지막 확인 버전" 줄을 새 버전으로 바꿉니다.
4. 스크린숏을 다시 찍을 때는 [images-todo.md](images-todo.md)를 봅니다.
5. `pytest tests/test_docs.py tests/test_sync_wiki.py tests/test_release_notes.py`를 돌립니다.
