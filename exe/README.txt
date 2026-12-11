askdb @VERSION@ (@PLATFORM@)
폴더·GitHub 저장소·웹사이트를 지정하면 DuckDB 한 곳에 모아 AI가 SQL로 분석합니다.
Python 설치는 필요 없습니다.

[실행]
1. 압축을 먼저 풉니다. 압축 파일 안에서 바로 실행하지 마세요.
2. askdb 폴더의 askdb.exe 를 두 번 누릅니다. (macOS·Linux는 askdb)
   검은 창이 뜨고 브라우저가 열립니다. 사용하는 동안 창을 닫지 마세요.
3. 끝내려면 그 창을 닫거나 Ctrl+C 를 누릅니다.
- askdb.exe 만 따로 옮기지 마세요. _internal 폴더가 함께 있어야 합니다.
- 프로젝트 저장 위치: %LOCALAPPDATA%\askdb\projects
  (macOS: ~/Library/Application Support/askdb/projects, Linux: ~/.local/share/askdb/projects)

[보안 경고]
이 프로그램은 코드 서명이 없습니다.
- Windows에서 "Windows의 PC 보호"(SmartScreen) 창이 뜨면 "추가 정보" → "실행"을 누르세요.
  압축을 풀기 전에 zip 파일의 속성에서 "차단 해제"를 선택해도 됩니다.
- macOS: 터미널에서  xattr -dr com.apple.quarantine askdb폴더경로  를 한 번 실행하세요.
- 회사 보안 정책이 실행을 막으면 IT 담당자에게 문의하세요.

[함께 필요한 것]
- Git: GitHub 저장소를 대상으로 쓸 때 필요합니다. Windows는 Git for Windows를 설치하세요.
- OpenCode: AI에게 질문하려면 따로 설치하고 모델을 연결해야 합니다.
  (OpenCode 대신 Claude API 를 쓸 수도 있습니다.)

[문제가 있을 때]
askdb 폴더를 연 뒤 탐색기 주소창에 powershell 을 입력해 창을 열고 실행합니다.

    .\askdb.exe doctor --no-model --output doctor.txt

만들어진 doctor.txt 를 확인한 뒤 보내 주세요. OpenCode 를 아직 설치하지 않았다면
"실행 파일: 실패"로 나오는 것이 정상입니다.

명령줄로도 쓸 수 있습니다: .\askdb.exe --help
