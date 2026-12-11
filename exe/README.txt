askdb @VERSION@ (@PLATFORM@)
폴더·GitHub 저장소·웹사이트를 지정하면 DuckDB 한 곳에 모아 AI가 SQL로 분석합니다.
Python 설치는 필요 없습니다.

[실행]
1. 압축을 먼저 풉니다. 압축 파일 안에서 바로 실행하지 마세요.
2. askdb 폴더의 askdb.exe 를 두 번 누릅니다. (macOS·Linux는 askdb)
   검은 창이 뜨고 askdb 창(주소창이 없는 Edge·Chrome 창)이 열립니다.
   Edge·Chrome 이 없으면 기본 브라우저로 열립니다. 사용하는 동안 검은 창을 닫지 마세요.
3. 끝내려면 검은 창을 닫거나 Ctrl+C 를 누릅니다.
- askdb.exe 만 따로 옮기지 마세요. _internal 폴더가 함께 있어야 합니다.
- 프로젝트 저장 위치: %LOCALAPPDATA%\askdb\projects
  (macOS: ~/Library/Application Support/askdb/projects, Linux: ~/.local/share/askdb/projects)

[일반 브라우저로 열기]
askdb 창이 열리지 않거나 일반 브라우저를 쓰려면, 환경 변수 ASKDB_WINDOW=browser 를 지정합니다.
Windows는 askdb 폴더에서 powershell 을 열고 다음처럼 실행합니다.

    $env:ASKDB_WINDOW = "browser"; .\askdb.exe

검은 창에 표시되는 ?token= 주소를 브라우저에 붙여 넣어도 됩니다.

[0.6에서 알아 둘 것]
- 대화는 프로젝트 폴더의 chats 폴더에 저장되어 다시 실행해도 남습니다. 질문, 답, 조회 결과
  (답마다 최대 500행), SQL 이 암호화 없이 들어갑니다. 삭제한 대화는 chats\trash 로 옮겨지고
  30일이 지나면 지워집니다. 화면에 복원 버튼은 없습니다.
- 질문할 때 그 질문과 맞는 문서·코드 조각이 질문과 함께 AI 모델로 전송됩니다.
- 이전 버전에서 만든 프로젝트는 다시 동기화해야 새로 지원하는 코드·설정 파일이 들어갑니다.
- 동시에 3개까지 답합니다. 동시에 물을 때만 실패하면 ASKDB_MAX_ASKS=1 로 지정하세요
  (위의 ASKDB_WINDOW 와 같은 방법).
- 0.6의 Windows·Linux 실행 파일은 아직 시험하지 않았습니다.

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
