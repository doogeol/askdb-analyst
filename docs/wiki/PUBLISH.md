# 위키에 올리는 법 (PUBLISH)

이 파일은 위키 페이지가 아닙니다. `docs/wiki/`의 페이지를 GitHub 위키(`https://github.com/doogeol/askdb-analyst/wiki`)에 올리는 순서입니다. `scripts/sync_wiki.py`는 이 파일을 위키로 복사하지 않습니다.

상태: 아래 명령은 이 문서를 쓴 단계에서 실행하지 않았습니다. 위키 저장소를 받거나 올린 적이 없습니다.

## 1. 한 번만 하는 준비 (저장소 주인이 합니다)

1. 위키 켜기. 지금 이 저장소는 위키가 꺼져 있습니다(`has_wiki=false`). 저장소 설정의 Settings › Features › Wikis를 켜거나, 저장소 주인이 아래 명령을 실행합니다. 이 단계는 저장소 설정을 바꾸는 일이라 주인이 직접 합니다.

   ```bash
   gh api -X PATCH repos/doogeol/askdb-analyst -f has_wiki=true
   ```

2. 첫 페이지 만들기. GitHub는 웹 화면에서 위키 페이지를 한 번 만들어야 `askdb-analyst.wiki.git` 저장소를 만듭니다(알려진 제한). 위키 탭에서 "Create the first page"로 내용이 아무것이나 있는 `Home` 페이지를 저장합니다. 다음 단계의 동기화가 이 페이지를 `docs/wiki/Home.md`로 덮어씁니다.

## 2. 올리기 (매번)

저장소 맨 위 폴더에서 실행합니다. `../askdb-analyst.wiki`는 예시 경로입니다.

```bash
git clone https://github.com/doogeol/askdb-analyst.wiki.git ../askdb-analyst.wiki
python scripts/sync_wiki.py ../askdb-analyst.wiki --dry-run
python scripts/sync_wiki.py ../askdb-analyst.wiki
git -C ../askdb-analyst.wiki status
git -C ../askdb-analyst.wiki diff
git -C ../askdb-analyst.wiki add -A
git -C ../askdb-analyst.wiki commit -m "Sync wiki from docs/wiki"
git -C ../askdb-analyst.wiki push
```

이미 받아 둔 위키 저장소가 있으면 `git clone` 대신 `git -C ../askdb-analyst.wiki pull`을 합니다.

## sync_wiki.py가 하는 일

| 순서 | 하는 일 |
|---|---|
| 1 | 원본 폴더(기본 `docs/wiki`)가 없거나 페이지가 없으면 멈춥니다 |
| 2 | 대상이 git 저장소의 맨 위 폴더가 아니거나, 이 저장소 자체이거나, 고치지 않고 둔 변경(`git status --porcelain`)이 있으면 멈춥니다 |
| 3 | 모든 링크를 검사합니다. `[글](페이지)`, `[[페이지]]`, `[[글|페이지]]`는 원본 폴더의 페이지여야 하고, 저장소 파일 링크(`https://github.com/doogeol/askdb-analyst/blob/main/…`)와 그림 링크(`https://raw.githubusercontent.com/doogeol/askdb-analyst/main/…`)는 이 저장소에 있어야 합니다. 깨진 링크가 하나라도 있으면 아무것도 복사하지 않고 목록을 보여 줍니다 |
| 4 | `PUBLISH.md`를 뺀 모든 `*.md`를 복사합니다 |
| 5 | 원본에 없는 대상의 `*.md` 페이지(맨 위 폴더만)를 지우고 이름을 보여 줍니다. `.git`, 하위 폴더, `*.md`가 아닌 파일은 건드리지 않습니다 |
| 6 | 더함·바꿈·같음·지움 개수를 보여 줍니다. `--dry-run`은 같은 결과를 보여 주기만 하고 아무것도 바꾸지 않습니다 |

커밋, push, 네트워크 접속은 하지 않습니다.

| 끝 코드 | 뜻 |
|---|---|
| `0` | 끝남(`--dry-run`이면 문제 없음) |
| `2` | 명령줄이 틀림 |
| `3` | 원본 폴더가 없거나 페이지가 없음 |
| `4` | 대상이 git 저장소의 맨 위 폴더가 아니거나 이 저장소 자체 |
| `5` | 대상에 고치지 않고 둔 변경이 있음 |
| `6` | 원본 페이지에 깨진 링크가 있음 |

## 주의

- 위키 웹 화면에서 직접 고친 내용은 다음 동기화 때 덮어쓰거나 지웁니다. 고칠 것은 저장소의 `docs/wiki/`에서 고칩니다.
- 올리기 전에 `python -m pytest tests/test_docs.py tests/test_sync_wiki.py`를 돌립니다.
