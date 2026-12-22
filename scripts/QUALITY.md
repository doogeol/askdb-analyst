# AskDB 오프라인 품질 검사

이 점수는 정해진 시나리오의 통과율입니다. 사용자의 실제 만족도, AI 답변의 전반적 정확성이나 보안 인증을 의미하지 않습니다. 기본 비교 기준은 0.8.14.6입니다.

## 계산 방법

- 기능 22개 영역은 `quality_gate.py`가 분류합니다. 파일별로 통과한 테스트 수를 전체 수로 나눈 뒤 영역 안에서 각 파일에 같은 가중치를 줍니다. 여러 기능이 한 파일에 있으면 기능별로 나눠 계산합니다. 전체 평균으로 약한 영역을 가리지 않습니다.
- 실패 또는 필수 항목의 건너뜀이 있으면 해당 영역의 상한은 89점입니다. 환경에 따라 실행할 수 없는 항목도 분모에 포함합니다. 보고서의 문제 목록에서 이유를 볼 수 있습니다. 누락된 파일과 건수 불일치, 중복 사례, 알 수 없는 검사는 집계를 중단합니다.
- 대화 응답 시간은 로컬 모의 응답이 240ms 후 첫 본문, 500ms 후 최종 답변을 내는 조건에서 측정합니다. 전송 표시, 첫 본문, 최종 답변의 p95 목표는 각각 150ms, 1,500ms, 2,000ms 이내입니다. 두 표시 단계에서 모의 지연을 뺀 추가 시간은 각각 150ms 이내이고, 모든 답변의 시간이 다시 열어도 보여야 합니다.
- 자료 처리 속도는 합성 메일 508통과 문서 500개의 최초·무변경·선택 동기화 중앙값을 각각 8초, 1초, 2초와 비교합니다. 업로드 1,000건 중 500건을 제외한 작업의 목표는 400ms 이내입니다. 데이터 개수도 검사합니다.
- 화면 검사는 9개 메뉴에서 390px와 1,366px, 밝은 테마와 어두운 테마를 교차한 36가지 조건입니다. axe-core의 자동 위반과 페이지 오류가 없고 가로 넘침이 1px 이내여야 합니다. 색상 대비 등 자동 판정을 보류한 항목은 결과 JSON의 review에서 따로 확인합니다.
- 시간과 화면은 각 검사를 한 표씩 계산합니다. 25개 영역이 모두 90점을 초과해야 통과합니다. Windows·macOS·Linux 실행 파일 검증은 별도입니다.

## 실행

격리된 개발 환경에서 `.[dev,mail,docs]`, Playwright와 Chromium, Chrome, axe-core 4.10.3의 로컬 파일을 준비합니다. GitHub Actions의 test 워크플로와 동일한 의미 검색 의존성, 선택 기능에 필요한 도구도 준비합니다. 브라우저 테스트 일부는 POSIX 실행 스크립트를 사용합니다. 실제 AI 호출은 제외합니다. 속도 측정은 다른 테스트와 동시에 실행하지 않습니다.

```sh
out=$(mktemp -d)
python -m pytest --collect-only -m "not live" -q tests > "$out/inventory.txt"
python -m pytest -q -o junit_family=legacy --junitxml="$out/core.xml" tests/test_*.py
python -m pytest -q -m browser -o junit_family=legacy --junitxml="$out/browser.xml" tests/browser --ignore=tests/browser/test_navigation_budget.py
ASKDB_PERF=1 python -m pytest -q -m browser -o junit_family=legacy --junitxml="$out/navigation.xml" tests/browser/test_navigation_budget.py
python scripts/chat_latency.py --samples 12 --output "$out/chat.json"
python scripts/sync_profile.py --runs 5 > "$out/sync.json"
python scripts/quality_ui.py --axe node_modules/axe-core/axe.min.js --output "$out/ui.json"
python scripts/quality_gate.py "$out" --inventory "$out/inventory.txt" --commit "$(git rev-parse --short HEAD)" --output "$out/results.json"
```

여러 프로세스로 나눌 경우 각 테스트 파일은 한 번만 포함하고 동일한 폴더에 다른 XML 파일 이름으로 저장합니다. 비교할 때는 이전 소스에도 신규 시나리오와 같은 측정 도구를 적용합니다. 추가된 JS 모듈 등 버전에 따라 자동 수집 건수가 다를 수 있어 각 버전에서 목록을 다시 수집합니다. 결과 파일은 목표에 미달해도 생성됩니다.

```sh
python scripts/quality_report.py before/results.json after/results.json quality.html
```
