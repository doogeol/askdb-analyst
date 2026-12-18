# Claude Code는 조건 없이 실행합니다 (always-run)

요청: "Claude는 이상한 조건을 붙이지 말고 무조건 실행되게 해 주세요." 회사 PC에서 Claude Code(명령줄, 회사 PC의 로그인·프록시)를
주 연결로 쓰는데, askdb가 스스로 만든 사전 조건 때문에 실행이 막혔습니다.

원칙:

- (a) **안전 조건은 그대로 둡니다.** 읽기 전용 데이터 접근(SELECT만), 쓰기·실행 도구 금지, 프로젝트 폴더 안에서만, 비밀값을 프롬프트에 넣지 않음, 새 전송 대상에 대한 동의.
- (b) **편의·호환 조건은 막지 않습니다.** 버전 확인, 옵션 지원 확인, 설정 검사, "먼저 연결 테스트", 등록·탐색 경로 확인, 로그인 상태 확인, 모르는 출력 형식, stderr 잡음, JSON 줄 읽기 실패, 모르는 이벤트, 빠진 필드. 일단 실행하고, 실패하면 Claude Code가 한 말을 그대로 보여 줍니다.

적용 범위: `cli_claude`(설정의 Claude Code 앱 연결)만입니다. Codex 앱 연결과 다른 연결은 그대로입니다. 코드 표시: `cli_claude.ALWAYS_RUN = True`, `apps.always_run(adapter)`.

## 실행 전에 막을 수 있던 조건과 분류

| # | 조건 (어디) | 예전 동작 | 분류 | 지금 |
|---|---|---|---|---|
| 1 | 최소 버전 `MIN_VERSION` 2.1.259 (`backends.detect`, `app_program`) | 낮으면 "2.1.259 이상이 필요합니다"로 거절 | (b) 버전 검사 | 막지 않음. 버전은 기록만 하고 실행. 받지 않는 옵션은 아래 호환 모드가 처리 |
| 2 | `--version` 이 숫자를 안 줌·5초 안에 끝나지 않음 (`detect`, `is_the_cli`) | "버전을 확인하지 못했습니다"로 거절, Windows에서는 후보를 버림 | (b) 탐지 검사 | 막지 않음. 기다리는 시간 15초, 그래도 답이 없으면 실행할 수 있는 첫 후보를 확인 없이 씀 (`found_on_windows`) |
| 3 | `--help` 실패 또는 `REQUIRED_FLAGS` 14개가 `--help`에 없음 (`app_program`) | "도구를 제한하는 데 필요한 옵션이 없습니다"로 거절 | (b) 옵션 지원 확인 | 막지 않음. 실제 실행에서 거절된 옵션만 뺌 |
| 4 | `.cmd/.bat`로만 찾음 (`osdep.is_batch`, `BATCH_APP`) | 거절 | (b) 셸 호환 | 모르는 형식의 `.cmd`는 `cmd.exe /d /s /c call "<경로>"` 로 실행. 단, 인자에 `% ^ & \| < > ! "` 나 줄바꿈이 있으면 실행하지 않고 claude.exe 경로를 넣으라고 안내 (BatBadBut 방지, 질문은 stdin) |
| 5 | npm shim(.cmd)의 형식을 모름 (`winshim.resolve_shim`) | 거절 | (b) | 4와 같음 |
| 6 | 사용자가 넣은 실행 파일 경로의 `--version`이 Claude Code라고 안 함 (`set_app_bin`) | 저장 거절 | (b) | 저장함. 데스크톱 앱(Claude.exe) 자체는 계속 거절 |
| 7 | `claude auth status`가 "로그인 안 됨" 또는 "클라우드 계정" (`app_problem`, `grant_app_consent`) | 거절, 동의도 못 함 | (b) 로그인 상태 확인 | 막지 않음. 오래된 버전은 `auth status`가 없고, 회사 로그인을 모를 수 있음. 로그인이 정말 필요하면 실행이 그 말을 하고 askdb는 원문과 함께 보여 줌 |
| 8 | 동의가 로그인 종류에 묶임 (`apps.consented`) | 확인이 "알 수 없음"으로 흔들리면 동의가 풀림 | (b) | 확인이 `none/unknown`이면 동의 유지. 다른 종류(개인→조직 등)로 바뀌면 다시 물음 |
| 9 | 화면 없음·SSH 접속 (`apps.refusal` → `NO_DESKTOP`) | 거절 | (b) | 막지 않음 |
| 10 | Claude 설정 폴더가 네트워크 드라이브 (`NETWORK_HOME`) | 거절 (회사 PC의 로밍 프로필) | (b) | 막지 않음 |
| 11 | 관리자 설정(managed-settings) 파일을 못 읽음 (`MANAGED_UNREAD`) | 거절 | (b) | 막지 않음 |
| 12 | 관리자 설정이 apiKeyHelper·주소·키를 줌 (`MANAGED_ROUTE`) | 거절 | (a) 새 전송 대상 동의 | 거절 대신 회사 환경 동의 카드에 `관리자 설정:<이름>`과 주소로 나타남. `이 환경 그대로 사용`을 누르면 실행 |
| 13 | 환경 변수의 키·주소(ANTHROPIC_BASE_URL 등) (`apps.env_problem`) | 동의 전까지 대기 | (a) 새 전송 대상 동의 | 그대로 (동의 카드) |
| 14 | 데이터 전송 동의 (`NO_CONSENT`) | 동의 전까지 대기 | (a) | 그대로 |
| 15 | 서버판·`ASKDB_EXTERNAL_APPS=off`·정책 파일 (`apps.unavailable`) | 거절 | (a) 관리자 정책 | 그대로 |
| 16 | 화면에서 누르지 않은 작업(일괄·터미널) (`app_usage.refusal`) | '더 넓게 쓰기'를 켜야 함 | (a) 본인 결정(요금) | 그대로. 화면에서 누른 질문은 원래 조건 없음 |
| 17 | 연결 테스트 실패 기록 (`status_of` → `proof_failed`) | 질문을 멈춤 ("사용을 멈췄습니다") | (b) "먼저 테스트" | 막지 않음. 경고만. 테스트는 선택 단추로 남음 |
| 18 | 자동 배경 연결 확인 (`kick_proof`) | 질문과 별도로 요청 1회, 실패하면 17로 막힘 | (b) | 하지 않음. 첫 질문이 곧 테스트 |
| 19 | 실행의 init 이벤트에 askdb 외 도구·서버·플러그인 (`check_init`) | 실행 중단 | (b)+(a) | 기록만(근거). 잠금(내장 도구 끔·금지 목록·허용 목록·dontAsk)으로 쓸 수 없고, 실제로 부르면 즉시 중단 |
| 20 | init의 도구 목록 형식을 못 읽음 | 실행 중단 | (b) 모르는 형식 | 기록만. 도구 호출을 하나하나 검사 |
| 21 | init 없이 도구 사용 (`NOT_LISTED`) | 위반으로 중단 | (b) 빠진 이벤트 | 기록만. 호출마다 검사 |
| 22 | init의 `apiKeySource`가 키 (`API 키로 실행됨`) | 중단 | (b) 결제 경로 | 기록만. 회사의 /login 키·apiKeyHelper가 여기에 해당 |
| 23 | init의 permissionMode가 dontAsk가 아님 | 중단 | (a) | `bypassPermissions`·`acceptEdits` 등은 계속 중단. `default`는 허용(-p 실행은 허용 목록 밖 도구를 거절) |
| 24 | askdb 도구 서버가 init에 "연결됨"으로 안 나옴 (`missing` → `lost`) | 몇 초 뒤 중단 | (b) | 중단하지 않음. 실행이 스스로 끝나고 이유를 말함 |
| 25 | 결과의 종료 코드·`announced` 요구 (`complete_app`, `ask_plain`) | init이 없거나 서버가 빠지면 답을 버림 | (b) | 끝 이벤트가 성공이고 글이 있으면 받음. 종료 코드가 0이 아니어도 받음 |
| 26 | 출력 줄이 JSON이 아님·모르는 이벤트·추가 필드 | (이미 건너뜀) | (b) | 그대로 건너뜀. 아무 이벤트도 없이 글만 나오면 `json`, 그다음 `text` 출력 형식으로 다시 실행 |
| 27 | 실패 메시지 (`app_failure`) | askdb가 만든 요약만 | (b) | 한국어 요약 + `(원문: …)` Claude Code가 한 말(비밀값 가림). 네트워크·프록시·인증서 오류 문장 추가 |
| 28 | 옵션 거절 ("unknown option") | 실패로 끝남 | (b) | 호환 모드: 아래 순서로 옵션을 빼고 다시 실행, 성공한 조합을 실행 파일+버전별로 기억 |
| 29 | 12회·20회 한도 | 질문을 멈춤 | (b) | 이 브랜치에서 건드리지 않음. `limits-x2`(7651ebd)가 없앰 |
| 30 | 한 계정에 한 번에 한 실행 (`app_lock`) | 차례를 기다림 | 조건 아님(대기) | 그대로 |
| 31 | `.ps1`만 있음 (`check_candidate`) | 쓰지 않음 | (b) | 그대로. PowerShell은 빈 인자(`--tools ""`)를 잃어 뒤의 금지 목록을 망가뜨릴 수 있음. npm은 같은 폴더에 `claude.cmd`를 함께 만들므로 그것을 씀 |
| 32 | 출력에 도구 호출이 안 보이는데 askdb 도구가 쓰임 (`UNWATCHED`) | 연결 테스트 실패 → 17로 막힘 | (a)+(b) | 전체 잠금(`--tools ""`+dontAsk)이 살아 있으면 근거에 기록하고 계속. 호환 모드로 잠금이 줄었으면 위반으로 중단 |
| 33 | 다른 Claude Code 세션이 남긴 변수 제거 (`cli_claude.inherited`) | `CLAUDE_CODE_*` 전부 제거 | (b) 환경 | 본인 설정 변수(`CLAUDE_CODE_GIT_BASH_PATH`, `CLAUDE_CODE_CLIENT_CERT/KEY/KEY_PASSPHRASE`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS` 등)는 그대로 물려줌. 프록시(`HTTPS_PROXY`)·인증서(`NODE_EXTRA_CA_CERTS`)·`CLAUDE_CONFIG_DIR`은 원래 그대로 |

## 호환 모드 (옵션 거절 시)

| 단계 | 내용 |
|---|---|
| 알아보기 | 종료 코드가 0이 아니고 이벤트가 하나도 없으며 stderr/stdout에 "unknown option", "unexpected argument", "is invalid. Allowed choices", "Usage:" 등이 있으면 옵션 거절로 봄 (`claude_compat.usage_error`) |
| 이름이 나온 옵션 | 그 옵션만 뺌. 값이 거절된 `--permission-mode dontAsk` 는 `default` 로 바꿈 |
| 이름이 없는 거절 | 아래 순서로 하나씩 뺌: `--permission-prompts`, `--disable-slash-commands`, `--effort`, `--no-session-persistence`, `--include-partial-messages`, `--verbose`, `--strict-mcp-config`, `--tools`, `--model` |
| 잠금 | `--mcp-config`, `--allowedTools`, `--disallowedTools`, `--permission-mode` 는 빼지 않음. `--allowedTools`/`--disallowedTools` 가 거절되면 `--allowed-tools`/`--disallowed-tools` 로 다시. 그것도 거절되면 실행하지 않고 "잠금 없이는 실행하지 않습니다. 해결: 터미널에서 `claude update`" + 원문 |
| 출력 형식 | 이벤트를 하나도 못 읽고 글만 나오면 `stream-json` → `json` → `text`. 실시간 감시가 없는 `json`·`text`는 `--tools ""`와 dontAsk가 둘 다 살아 있을 때만 (`claude_compat.protection`) |
| 한 번 더 | 자기 이유(로그인·한도·네트워크) 없이 실패하고 아무 일도 안 한 실행은 호환 세트(선택 옵션 대부분 제외)로 한 번만 다시 |
| 기억 | 성공한 조합을 `<설정 폴더>/claude-compat.json` 에 실행 파일 경로+버전별로 저장. 다음 질문은 바로 그 조합으로 시작. 버전이 바뀌면 전체 세트부터 다시 |
| 보이는 곳 | 답의 근거 칸: `호환 모드: 이 Claude Code(1.0.3)가 받지 않는 옵션을 조정해 실행했습니다(--effort, …). 읽기 전용 잠금…은 그대로입니다.` 감시가 기록한 내용(추가 도구가 보였음 등)도 같은 줄에 |

## 그대로 지키는 안전 장치 (always-run에서도)

| 장치 | 어떻게 |
|---|---|
| SELECT만 | askdb 도구 서버(`run_sql`)의 검사. Claude Code 옵션과 무관 |
| 쓰기·실행 도구 금지 | `--tools ""`(가능하면), `--disallowedTools` 내장 도구 전부, `--allowedTools` askdb 도구만, `--permission-mode dontAsk`(또는 default). 실행 중 askdb 것이 아닌 도구 호출 이벤트가 보이면 즉시 중단(`Violation`) |
| 폴더 | 실행 폴더는 빈 `work/`; 끝난 뒤 새 파일이 있으면 위반 |
| 비밀값 | 명령줄에 사용자 글 없음(질문은 stdin). 환경 변수는 사용자의 것을 그대로 물려줌(프록시·인증서·CLAUDE_CONFIG_DIR·로그인), 다른 Claude Code 세션이 남긴 변수만 뺌 |
| 새 전송 대상 | 환경 변수·관리자 설정의 주소·키는 동의 카드. 동의 없이는 실행하지 않음 |
| 잠금을 못 걸 때 | 실행하지 않고 이유와 한 줄 해결(`claude update`)을 보여 줌 |

## 다른 브랜치와 겹치는 곳

| 브랜치 | 겹치는 파일·자리 | 정도 |
|---|---|---|
| keep-session (affdf56) | `backends.OneShotSession.command`의 `adapter.plan(...)` 호출 바로 아래 한 줄(호환 적용), `OneShotSession.__init__` 끝, `complete_app`·`ask_cli` 끝부분 한 줄씩, `cli_claude.py` 의 `plan`·`parse_event` 근처는 건드리지 않음 | 작은 문맥 충돌 가능. `session_for`/`session_flags` 자리는 그대로. 호환 모드는 `--session-id`/`--resume` 을 빼지 않음(거절되면 원문과 함께 멈춤) |
| limits-x2 (7651ebd) | `web.py` `make_entry` 한 줄, `backends.py` 다른 자리 | 충돌 없을 것으로 봄. 12회·20회 한도는 여기서 건드리지 않음 |
| sub-workers (8105fec) | `backends.py` `complete_app`·`ask_cli` 시작부 | `ask_cli` 끝(`answer.compat`)과 `complete_app` 의 `announced` 줄이 가까움. 작은 충돌 가능 |

## 확인한 것과 못한 것

- 흉내 낸 Claude Code(`tests/fakes/fake_claude.py`)로 확인: 옵션이 없는 옛 버전, 새 이벤트·필드, stderr 잡음, 0이 아닌 종료 코드와 정상 결과, 스트림 실패, 로그인 필요, 사용 한도, 네트워크 오류, 옵션 거절과 버전별 기억, 잠금 옵션 거절 시 실행 거부, 호환 모드에서도 금지 도구 호출 시 중단, 사전 확인이 실행을 막지 않음, 공백·한글이 있는 `.cmd` 경로(순수 함수 시험), 실제 브라우저에서 첫 질문이 바로 답함.
- **진짜 Claude Code로 Windows에서 확인하지 않았습니다.** 특히 `cmd.exe /d /s /c call` 경로, 실제 오래된·새 버전의 거절 문구, 회사 프록시·인증서 환경, 관리자 설정 카드는 업무 PC에서 확인이 필요합니다.


## 0.8.10.1: `--restricted` 없음

`--restricted` 는 본인 설정 파일(사용자·프로젝트·로컬)을 무시하게 해서, 그 안에 있는 로그인(apiKeyHelper 등)이 빠져 업무 PC에서 '로그인되어 있지 않습니다'가 났습니다. 0.8.10.1부터 붙이지 않고, askdb 자신의 설정 층이나 읽을 설정 고르기도 넣지 않습니다(Claude Code를 있는 그대로 실행, 조직 보안 설정 우회 없음). 본인·관리자 설정의 훅과 플러그인은 그대로 돌며, 훅 이벤트가 보이면 근거 칸에 적습니다. 내장 도구 끔·금지 목록(새 이름 PowerShell 등 포함)·`--strict-mcp-config`·askdb 도구만 허용·dontAsk·슬래시 명령 끔·허용 밖 도구 호출 시 중지는 그대로입니다. 본인 설정의 apiKeyHelper 키는 본인 로그인으로 봅니다.

## 0.8.10.2: 플러그인은 보지 않음

연결 테스트의 제한 확인(P4)은 질문 실행과 같은 기준(`judge_init`)으로 판정합니다. 플러그인(본인·관리자·그 밖의 것)은 테스트·질문·세션 유지 어디에서도 보지 않고 근거 칸에도 적지 않습니다. 플러그인이 가져온 도구를 부르면 다른 허용 밖 도구처럼 실행을 멈춥니다. 늘 실행되는 앱 연결은 테스트 결과와 상관없이 질문할 수 있고, 바로 바꾸기도 테스트 통과 기록을 요구하지 않습니다.

## 0.8.10.3: 도구는 결과로 판정

Claude Code 실행에서 askdb 도구가 아닌 도구(플러그인의 같은 이름 run_sql 등)의 호출은 tool_result로 판정합니다. 거절되면 계속하고(근거에도 적지 않음), 성공하면 그 질문만 멈추며 연결 테스트 통과 기록은 취소하지 않습니다. 파일·웹·권한 방식·결과와 짝지을 수 없는 호출은 전처럼 멈추고 기록을 취소합니다. Claude Code의 질문 지시에 askdb 도구만 쓰라는 문장을 더했습니다.
