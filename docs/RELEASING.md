# 릴리즈하는 방법

askdb 한 버전(예: 0.8.5)을 내는 순서입니다. 명령은 저장소 맨 위 폴더에서 실행합니다.

## 1. 버전 올리기

- `askdb/__init__.py`의 `__version__`과 `pyproject.toml`의 `version`을 새 버전으로 바꿉니다. 둘은 같아야 합니다.
- README의 버전 배지(`img.shields.io/badge/version-X.Y.Z-blue`)와 "최신 버전은 **X.Y.Z**입니다" 문장도 `askdb.__version__`과 같게 바꿉니다.
- 실행 파일 압축(`exe/make_zip.py`)은 이 버전으로 `askdb-<버전>-<os>-<arch>.zip`(Linux는 `.tar.gz`도)을 만듭니다.

## 2. 릴리즈 노트 쓰기

- `docs/release-notes-TEMPLATE.md`를 `docs/release-notes-<버전>.md`로 복사해서 채웁니다. 규칙은 템플릿 맨 위 주석에 있습니다:
  절 여섯 개(한눈에 보기 → 변경 내용 → 확인하지 못한 것 → 알려진 제한 → 업그레이드 방법 → 내려받기)를 이 순서로,
  표의 열 이름은 템플릿 그대로, 구분은 새 기능·개선·수정·보안·주의 중 하나, 업그레이드 방법은 번호 줄 세 줄.
- 업무 PC나 실제 모델로 확인하지 않은 것은 "확인하지 못한 것" 표에 적습니다. 확인한 것만 확인했다고 씁니다.
- 비밀값, 내부 주소(사설 IP, `*.local`·`*.corp`·`*.internal` 같은 이름), 조직 내부 이름은 쓰지 않습니다.
- `## 내려받기`에는 `{{ASSET_TABLE}}` 줄만 둡니다. 릴리즈가 만들어진 뒤 6단계에서 채웁니다.
- 검사:

  ```
  python scripts/release_notes.py check docs/release-notes-<버전>.md
  ```

  문제가 있으면 `파일:줄: 메시지`를 출력하고 0이 아닌 값으로 끝납니다. `tests/test_release_notes.py`도
  `docs/release-notes-*.md` 전부를 같은 규칙으로 검사합니다.

## 3. CHANGELOG.md 고치기

맨 위에 `## <버전> — <날짜>`와 `구분 | 항목` 표(한눈에 보기에서 3~8행), `[릴리즈 노트](docs/release-notes-<버전>.md)` 링크를 넣습니다.

## 4. 시험과 커밋

- `python -m pytest`로 시험을 돌립니다. GitHub의 `test` 워크플로(`.github/workflows/test.yml`)는 push와 pull request마다 돕니다.
- 버전·릴리즈 노트·README·CHANGELOG를 커밋합니다. 다음 단계의 태그는 이 커밋에 답니다.

## 5. 태그 올리기 (빌드와 릴리즈는 워크플로가 합니다)

```
git tag v<버전>
git push origin v<버전>
```

`v*` 태그가 올라가면 `.github/workflows/release.yml`이 다음을 합니다:

1. `build` 작업: windows-latest, macos-latest, ubuntu-latest(오래된 glibc용으로 `python:3.12-bullseye` 컨테이너)에서 각각
   Python 3.12로 `.[docs,mail]`과 PyInstaller를 설치하고(Linux가 아니면 `.[desktop]`도), 의미 검색 실행 구성 요소
   (onnxruntime·tokenizers·numpy, 고정 버전)를 넣고, `exe/fetch_model.py`로 모델을 받아 `askdb/vectors.py`에 고정한
   sha256과 대조하고, `exe/askdb.spec`로 PyInstaller 빌드, `exe/make_zip.py`로 압축, `exe/smoke_test.py`로 만든 실행 파일을
   기본 점검(smoke test)합니다. 결과(`dist/askdb-*.zip`, `dist/askdb-*.tar.gz`)를 워크플로 산출물로 올립니다.
2. `release` 작업: 세 OS의 빌드와 기본 점검이 모두 통과한 뒤에만, 산출물을 내려받아
   `gh release create <태그> dist/*.zip dist/*.tar.gz --verify-tag --title "askdb <태그>"`로 GitHub 릴리즈를 만듭니다.
   이때 릴리즈 설명은 워크플로에 적힌 짧은 Windows 안내 문장 하나뿐입니다. 릴리즈 노트는 다음 단계에서 넣습니다.

태그 없이 Actions 화면에서 직접 실행(`workflow_dispatch`)하면 빌드와 기본 점검만 하고 릴리즈는 만들지 않습니다.

## 6. 릴리즈 설명을 릴리즈 노트로 바꾸기

릴리즈에 파일이 다 올라간 것을 확인한 뒤:

```
gh release view v<버전> --json assets > assets.json
python scripts/release_notes.py render docs/release-notes-<버전>.md --assets assets.json > notes.md
gh release edit v<버전> --notes-file notes.md
```

`render`는 노트를 다시 검사하고, 템플릿 주석(`<!-- … -->`)을 지우고, `{{ASSET_TABLE}}`을 `OS | 파일 | 크기` 표로 바꿉니다.
OS는 파일 이름으로 정하고(windows → Windows, macos/darwin → macOS, linux → Linux, 그 밖은 기타), 크기는
MB(1024 × 1024 바이트) 소수 한 자리입니다. 표만 보고 싶으면 `fill-assets`를 씁니다
(`python scripts/release_notes.py fill-assets docs/release-notes-<버전>.md --assets assets.json`). 저장소의
`docs/release-notes-<버전>.md`에는 `{{ASSET_TABLE}}` 줄을 그대로 둡니다.

## 7. 마무리

- 릴리즈 페이지에서 노트와 내려받기 표가 맞는지 봅니다.
- README의 버전 표시와 `askdb.__version__`, CHANGELOG.md의 맨 위 버전이 모두 같은지 확인합니다.
