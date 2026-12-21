# askdb 0.8.10.6 릴리즈 노트

0.8.10.6 · 2026-12-21 · 자료 추가 화면에서 파일과 폴더 선택, 클래식 Outlook 연결

## 한눈에 보기

| 구분 | 항목 | 설명 | 사용자가 할 일 |
|---|---|---|---|
| 수정 | 자료 추가 | 앱 안에서 폴더와 파일을 고릅니다 | 자료 추가 → 폴더에서 선택 창을 엽니다 |
| 새 기능 | Outlook | 클래식 Outlook에서 열어 둔 특정 PST·OST를 지정할 수 있습니다 | 파일 선택 후 Outlook을 켠 채 동기화를 누릅니다 |

## 변경 내용

### 자료 추가와 동기화

| 영역 | 변경 | 효과 |
|---|---|---|
| 선택 창 | 하위 폴더 이동과 경로 직접 입력을 지원합니다 | 원하는 위치로 바로 이동합니다 |
| Outlook | 지정한 파일의 경로로 저장소를 찾습니다 | 읽기에 동의하고 기간과 폴더를 고를 수 있습니다 |

## 확인하지 못한 것

| 항목 | 이유 | 확인 방법 |
|---|---|---|
| 실제 Outlook 연결 | 모의 Outlook으로 경로 선택을 시험했습니다 | 클래식 Outlook에서 같은 파일을 열고 동기화합니다 |

## 알려진 제한

| 항목 | 설명 |
|---|---|
| 일반 PST | 이 버전에서 일반 PST가 제외되는 오류를 0.8.10.7에서 수정했습니다 |
| 새 Outlook | Outlook COM 연결은 Windows의 클래식 Outlook에서 지원합니다 |

## 업그레이드 방법

1. 열려 있는 askdb를 종료합니다.
2. 운영체제에 맞는 파일을 내려받아 새 폴더에 압축을 풉니다.
3. Windows에서는 askdb.exe를 실행합니다.

## 내려받기

| OS | 파일 | 크기 |
|---|---|---|
| Windows | [`askdb-0.8.10.6-windows-x64.zip`](https://github.com/doogeol/askdb-analyst/releases/download/v0.8.10.6/askdb-0.8.10.6-windows-x64.zip) | 195.8 MB |
| macOS | [`askdb-0.8.10.6-macos-arm64.zip`](https://github.com/doogeol/askdb-analyst/releases/download/v0.8.10.6/askdb-0.8.10.6-macos-arm64.zip) | 388.0 MB |
| Linux | [`askdb-0.8.10.6-linux-x64.zip`](https://github.com/doogeol/askdb-analyst/releases/download/v0.8.10.6/askdb-0.8.10.6-linux-x64.zip) | 198.6 MB |
| Linux | [`askdb-0.8.10.6-linux-x86_64.tar.gz`](https://github.com/doogeol/askdb-analyst/releases/download/v0.8.10.6/askdb-0.8.10.6-linux-x86_64.tar.gz) | 197.8 MB |
