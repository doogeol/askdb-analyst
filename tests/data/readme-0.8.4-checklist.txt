# Code spans of the 0.8.4 README (before the docs refactor). Each must still appear in README.md or docs/guide/*.md.
# Lines starting with 'DROPPED: ' were wrong or reworded on purpose (reason after ' # ').
정정
0.6 이전
실시간으로 읽기
.docx
.pptx
.hwpx
.pdf
.hwp
.msg
.eml
.pst
.ost
[1]
[[링크]]
.env
[REDACTED]
examples/shop
askdb-<버전>-windows-x64.zip
askdb.exe
askdb-app.exe
추가 정보
실행
DROPPED: askdb-<버전>-macos-<arch>.zip # only arm64 is built; now askdb-<버전>-macos-arm64.zip
askdb
askdb.app
askdb-<버전>-linux-x86_64.tar.gz
README.txt
.venv/bin/askdb web
askdb app
시작하기
.venv/bin/askdb init projects/shop
자료 › 자료 추가
.venv/bin/askdb add projects/shop examples/shop/data --name shop
지금 동기화
.venv/bin/askdb sync projects/shop
설정 › AI 연결
대화
근거
.venv/bin/askdb ask projects/shop "월별 매출을 차트로 보여줘"
위키 › 새 노트
내보내기
설정 › 백업과 복원
owner/repo
--exclude
자료/경로 · N행
이어서 물어보기
wiki/정정/
위키 만들기
AI에게 시키기
⋯ › 공유…
공유…
설정 › 공유
자료 › 비교
비교
Git 기록 · 파일 보기
이 커밋의 변경
파일 보기
j
k
.[docs]
§3.5.1.2 · 212쪽
주장
설정 › 네트워크 (프록시)
자동
직접 입력
사용 안 함
접속 확인
HTTPS_PROXY
SSL_CERT_FILE
자료 추가 › 폴더
askdb pst-check "파일 경로"
미리보기 / 코드 보기
답의 표를 앱에 넣기
다운로드
위키에 저장
큰 창으로
백그라운드 작업
중지
127.0.0.1
chats/
%LOCALAPPDATA%\askdb\projects
exe/README.txt
projects/
askdb web
pip install -e ".[desktop]"
".[docs]"
agents.uploads
wiki
agents.root
brew install python@3.12
xcode-select --install
Activate.ps1
.venv/bin/askdb
.venv\Scripts\askdb
C:\Users\이름\Documents\매출
>
--output
where.exe opencode
$env:ASKDB_OPENCODE_BIN = "C:\...\opencode.exe"
LongPathsEnabled
C:\data
python-pptx
pip install -e .
DROPPED: pip install --index-url <사내 미러> -e . # placeholder reworded to <조직 미러> (no '사내')
-e '.[dev]'
sync
agents.skipped
askdb doctor
.html
.py
.js
.ts
.java
.go
.sql
.yml
.vue
.scala
.xml
.gradle
.properties
.tf
.ps1
docs.chunks
.
opencode
ant auth login
ANTHROPIC_API_KEY
askdb settings --backend claude_api
ASKDB_BACKEND=claude_api
연결 확인 중…
확인됨
PATH
ASKDB_OPENCODE_BIN
ASKDB_CLI_TIMEOUT
settings.headerTimeout
settings.chunkTimeout
false
~/.config/askdb/settings.json
%APPDATA%\askdb\settings.json
ASKDB_CONFIG_DIR
claude-opus-5-5
askdb settings --model
ASKDB_MODEL
ps
OPENCODE_CONFIG
opencode.json
설정됨(유지)
NO_PROXY
localhost
::1
opencode serve
run
ASKDB_MAX_ASKS=1
.cmd
opencode.exe
<주소>/chat/completions
https://서버/v1
?
#
{ }
저장됨 ••••끝4자리
Authorization: Bearer <키>
/models
.pem
NODE_EXTRA_CA_CERTS
vault.json
%APPDATA%\askdb\vault.json
~/.config/askdb/vault.json
project.yaml
ASKDB_DIRECT_KEY
직접 연결 (호스트)
HTTP_PROXY
claude
codex
auth status
…@builtin
apiKeySource
none
codex login
--help
--model
--effort
askdb eval
askdb ask
ANTHROPIC_BASE_URL
ANTHROPIC_AUTH_TOKEN
CLAUDE_CODE_OAUTH_TOKEN
CLAUDE_CODE_USE_BEDROCK
VERTEX
AWS_*
GOOGLE_APPLICATION_CREDENTIALS
OPENAI_BASE_URL
OPENAI_API_KEY
CODEX_API_KEY
scheme://호스트:포트
http://
--version
apiKeyHelper
CLAUDECODE
CLAUDE_CODE_*
CLAUDE_CONFIG_DIR
ASKDB_EXTERNAL_APPS=off
external-apps-off.txt
ASKDB_CLAUDE_CODE_BIN
~/Library/Application Support/Claude/claude-code/<버전>/…/claude
%USERPROFILE%\.local\bin\claude.exe
%LOCALAPPDATA%\Programs\claude-code
WinGet\Links
WinGet\Packages
%APPDATA%\npm
%ProgramFiles%\nodejs
%APPDATA%\Claude\claude-code\<버전>\…\claude.exe
claude --version
where.exe claude
cmd.exe /d /c where claude
Get-Command claude -All
$SHELL -i -l -c 'command -v claude'
claude.exe
claude.cmd
%APPDATA%\Claude\claude-code
.bat
&
node.exe
cli.js
opencode/...
clone
fetch
ls-remote
log
reset
diff
for-each-ref
ls-tree
cat-file
repos/
projects
이 위치 사용
다른 위치로 옮기기…
이전 사본 삭제…
askdb data move <폴더> [--skip-derived] [--yes]
askdb data recover
다른 위치 사용…
askdb data set
백업 폴더
askdb web <폴더>
ASKDB_DATA_DIR
askdb data show
askdb data set <폴더> [--yes]
--yes
askdb data set --default
다시 확인
settings.json
\\서버\공유
warehouse.duckdb
fsync
D:\…
askdb mcp
askdb pst-check
이 PC
서버 연결 추가
HKCU\…\Run
~/Library/LaunchAgents/com.askdb.app.plist
브라우저에서 열기
desktop.json
webview
ssh
~/.ssh/config
myserver
연결 테스트
github.com
askdb remote status
askdb remote stop
~/.local/bin/askdb remote ticket --front 18765
ssh -N -L …
KillUserProcesses=yes
loginctl enable-linger <사용자>
ssh.exe
AllowStreamLocalForwarding no
?token=
--window app
ASKDB_WINDOW=app
ASKDB_WINDOW=app|browser
--window
browser
askdb add
askdb review
overrides.yml
Ctrl/⌘+B
여러 개 선택
Alt+↑/↓
정렬과 펼치기
되돌리기
AI로 정리하기
적용
ASKDB_MAX_ASKS
1
▣ n
Alt+1
Alt+8
Alt+9
Alt+,
Alt+.
Alt+N
Alt+W
←
→
Home
End
Enter
Delete
Alt+Shift+←/→
Shift+F10
Alt
▾
opencode api --standalone GET /api/model
opencode models
--model 제공자/모델#단계
모델 · 추론 높음
variants
low
medium
high
reasoning_effort
opencode api --standalone
taskkill /T /F
.md
.xlsx
⋯
요약
=
+
-
@
Esc
GET /chats/{id}/markdown?turn=N&upto=1
자료/경로:12-15
전체 화면으로
자료/경로:줄
file:
link:
docs.media
<프로젝트>/boards/
만들기
ASKDB_CITE=0
다시 켜기
지금 백업
<프로젝트 저장 폴더>/_backups/
artifacts/
categories.yml
evals.yml
semantic/
uploads/
wiki/
boards/
local/
sites/
.git
새 프로젝트로 복원…
자료 폴더 다시 연결
바꾸기…
askdb data set --backup-folder <폴더>
--backup-default
--keep N
_backups/
검사
다른 PC로 내보내기…
다른 폴더의 백업에서 복원
찾기
자료 폴더 연결
.gitignore
chats/trash/
local/version.json
<프로젝트>-<시각>-export.zip
삭제
location.json
askdb export <프로젝트> <폴더> [--no-chats] [--no-uploads] [--no-wiki] [--reports]
askdb import <zip 파일> --name <새 이름> [작업 공간]
max_pages
/docs
/docs/...
/docs/intro.html
/docs/
docs.search
raw.<소스>__pages (url, path, title, fetched_at, state)
raw.<소스>__<페이지>_t<k>
exclude
blog/*
include
state=stale
--no-pull
network
public
private
add --include
add --exclude
max_tables
keep_columns
email
shop__users.email
drop_columns
orders.csv
orders.json
askdb/agent.py
SYSTEM
status: reviewed
status: rejected
(추정)
semantic/models/10_orders.sql
dbt-duckdb
agents.*
pytest
pytest -m live
kind
sql
clarify
gold_sql
text
must_include
manual
reference
문항 추가
정답 SQL 확인
평가 실행
local/evals/
askdb eval <p> --gold-only
expected_rows
askdb eval <p> --repeat 3
ordered: true
artifacts/eval-*.json
expect: clarify
<프로젝트>/wiki/
## 메모
wiki/.gitignore
*
.txt
.rst
.adoc
wiki.part_chars
wiki_2
읽기 · 편집 · 마크다운 · 나란히
편집
마크다운
나란히
용어 규칙 주제 자료 개요
확정
Ctrl+S
차이 보기
최신 내용 불러오기
내 글로 덮어쓰기
local/wiki-drafts/
이전 버전
local/wiki-history/
설정
공유
링크로 공유
공유본 갱신
무기한 링크 허용
공유 끄기
내 개인 IP / 주소 (직접 입력)
10.12.34.56
DROPPED: pc-name.company.local # internal-looking example; now my-pc.example.local
vEthernet
가상 어댑터: 다른 사람이 열 수 없을 수 있습니다
접속 시험
주소가 바뀌었습니다
새 주소로 다시 만들기
1일 연장
1일 줄이기
날짜로 바꾸기
3일 4시간 남음
기한이 지난 링크입니다
기한이 지난 링크
다시 열기(새 기한)
시계 확인
0.0.0.0
새 링크로 바꾸기
share-log.jsonl
ASKDB_SHARE=off
share.json
"allowed": false
새 노트
AI에게 초안 시키기
저장
Ctrl+F
F3
Ctrl+H
Ctrl+G
F5
Alt+Z
Ctrl+Shift+S
Ctrl+P
Alt+Shift+N
Ctrl+N
T
W
Ctrl
−
0
wiki/assets/
[[제목]]
[[제목|표시]]
[[제목#소제목]]
[[
정보
/
Alt+Shift+↑↓
Tab
표
==강조==
> [!note]
#태그
wiki/.trash/
완전히 지우기
휴지통 비우기
HTML
HTML 파일 올리기
.htm
.mht
내려받기
.png
.jpg
.jpeg
.gif
.webp
.bmp
.mp4
.m4v
.webm
preconnect
dns-prefetch
<link>
<base>
askdb sync
자료 추가 › 웹사이트
Windows 프록시 설정 사용
시스템 설정 프록시 사용
PROXY 호스트:포트
$env:HTTPS_PROXY="http://호스트:포트"; $env:HTTP_PROXY=$env:HTTPS_PROXY
http://아이디:비밀번호@호스트:포트
%40
CONNECT
robots.txt
2 × max_pages + 5
Crawl-delay
429
