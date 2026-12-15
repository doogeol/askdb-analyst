# 그림 창고 계약 (piece 1) — 다른 조각이 기대는 것

설계: `design-spec-images.md` §2, §5. 이 문서는 **정확한 이름·모양**만 적는다. 구현이 다르면 이 문서를 고친다.
모두 모델 호출 없음. 기본 폴더 `<project>/specs/img/`.

## 1. 표 (`askdb/imgstore.py`: `TABLES`, `KINDS`, `create(con)`)

`docs.images` — 그림 하나 = sha 하나(문서와 무관). **source 열이 없다.**
`image_sha VARCHAR, bytes BIGINT, width INTEGER, height INTEGER, format VARCHAR, file VARCHAR, class VARCHAR,
class_by VARCHAR, decoration BOOLEAN, ocr_text VARCHAR, ocr_words VARCHAR, ocr_engine VARCHAR, description VARCHAR,
structured_json VARCHAR, schema VARCHAR, model VARCHAR, prompt_rev VARCHAR, read_at TIMESTAMP, confidence DOUBLE,
status VARCHAR, why VARCHAR, checks VARCHAR`

- `format`: png jpg gif webp bmp tiff svg emf wmf jp2. `file`: 폴더 안 파일 이름 `<sha>.<ext>`(프로젝트 `specs/img/`).
- `ocr_words`: JSON 문자열 `[{"t":글자,"x":int,"y":int,"w":int,"h":int}]`, 좌표 = **저장된 그림의 픽셀**(왼쪽 위 0,0).
- `status`: `listed`(L0만) | `ocr`(L1 끝, 글자가 비었어도) | `read` | `agreed` | `conflict` | `failed` | `skipped`.
  조각 1은 `listed/ocr/skipped` 만 쓴다. `why`: `too_big`, `no_decoder`, `no_engine`, `unsupported`, `remote`, 그 밖의 짧은 이유.
- `class`: 조각 1은 `decoration`(규칙) 과 캡션 낱말로 정한 종류(`table`,`timing`,`flow`,`block`,`schematic`,`chart`,`screenshot`)
  만 채우고 나머지는 NULL. `class_by='rule'`.
- `description/structured_json/schema/model/prompt_rev/read_at/confidence/checks`: 조각 3의 것. 조각 1은 NULL.

`docs.image_uses` — 어디에 쓰였나(source 열 있음, 좁은 사본에서 source 로 걸러짐):
`source VARCHAR, path VARCHAR, image_sha VARCHAR, use_id INTEGER, page INTEGER, bbox DOUBLE[], figure_id BIGINT,
section_id BIGINT, label VARCHAR, caption VARCHAR, origin VARCHAR, labels VARCHAR, labels_separate BOOLEAN, chunk_id BIGINT`

- `use_id`: (source, path) 안 1부터. `bbox`: 쪽(또는 그림) 좌표계의 `[x0,y0,x1,y1]`, 모르면 NULL(PDF 속 비트맵은 NULL).
- `origin`: `file | html | pdf_bitmap | pdf_render | slide | chat`. 조각 1: `file`, `pdf_bitmap`, `slide`.
- `chunk_id`: 이 쓰임이 낳은 `docs.chunks` 조각(`chunk_meta.kind='image'`), 없으면 NULL.

`docs.image_facts` — 조각 3이 채운다. 조각 1은 만들기만 한다:
`image_sha VARCHAR, fact_no INTEGER, kind VARCHAR, name VARCHAR, a VARCHAR, b VARCHAR, label VARCHAR, value_min DOUBLE,
value_typ DOUBLE, value_max DOUBLE, unit VARCHAR, cond VARCHAR, seen_in_ocr BOOLEAN, agree BOOLEAN`

**주의(좁은 사본)**: `docs.images` 와 `docs.image_facts` 에는 source 가 없다. `scoped.BY_SOURCE` 에 `docs.image_uses` 를
더하고, `docs.images/image_facts` 는 "남은 `image_uses` 에 있는 sha 만" 남기도록 `scoped.py` 가 고쳐져야 한다
(OCR 글자가 다른 출처 사본으로 새지 않게). 조각 1은 `scoped.py` 를 건드리지 않았다.

## 2. 캐시 (`<project>/specs/img/`)

- `<sha>.<ext>` 원본(또는 오림). `<sha>.json`: `{"v":1,"ocr":{"engine","text","words":[…],"width","height"},"l2":{…}}`.
  조각 1은 `ocr` 만 쓰고 `l2` 는 **그대로 보존**한다(조각 3이 쓴다). 쓰기는 임시 파일 + `osdep.replace`.
- `uses.json`: `{"<source>\u0000<path>": [use, …]}` 재사용(`reuse.py`)이 건너뛴 파일의 쓰임을 이어 주는 장부. 건드리지 말 것.

## 3. `askdb/imgstore.py`

```python
class Added(NamedTuple): sha: str; status: str; why: str|None; is_new: bool; width: int|None; height: int|None; format: str|None

class Store:
    def __init__(self, folder: Path, tmp: Path|None = None, limits: Limits = Limits(), engine=None): ...
    def add(self, data: bytes | Path, use: dict | None = None) -> Added      # 같은 sha는 파일을 한 번만 씀
    def crop(self, sha: str, bbox: tuple[int,int,int,int], use: dict | None = None) -> Added | None   # (x, y, w, h) 픽셀
    def set_pages(self, source: str, path: str, pages: int) -> None           # 반복(장식) 판정에 쓰는 쪽 수
    def read_text(self, progress=None, deadline: float|None = None) -> dict   # L1: {"read","cached","failed","skipped"}
    def chunks(self, first_id: int) -> tuple[list[tuple], list[tuple]]         # (docs.chunks 행, docs.chunk_meta 행), first_id+1부터. 쓰임의 chunk_id 를 채우므로 rows() 보다 먼저
    def rows(self) -> dict[str, list[tuple]]                                   # 위 표 이름 → 행
    def attach_figures(self, source, path, figures) -> None                    # PDF 비트맵 ↔ 같은 쪽의 캡션이 하나인 docs.figures 행
    def restore(self, reused) -> None; def save_ledger(self) -> None           # uses.json (재사용된 파일의 쓰임)
    def mark_repeats(self) -> None                                              # 5쪽 이상(또는 30%) 반복 = 장식
def create(con) -> None
def insert(con, rows: dict) -> None
def finish(store, con, first_chunk_id, reused=(), progress=None, deadline=None) -> int   # 동기화 끝: restore → read_text → chunks → rows 삽입; 만든 조각 수
def selfcheck(engine=None, tmp=None) -> list[dict]   # 회사 PC 자가 점검: [{"name","ok"(True/False/None=못 해 봄),"detail"}]
def render_selfcheck(results) -> str; main()          # `python -m askdb.imgstore` 가 화면에 찍고, 안 되는 것이 있으면 종료 코드 1
```

`use` 키(모두 선택): `source path origin page bbox figure_id section_id label caption labels labels_separate`.
`add` 는 모델 없이 L0 를 하고(형식·크기·sha·장식), 거절은 예외가 아니라 `Added.status='skipped'` + `why`.
조각 2(변환 HTML)는 `Store.add(bytes, {...origin:'html'...})` 와 `Store.crop` 와 `imgtools.crop` 만 부른다.
`read_text` 는 장식·`skipped` 를 읽지 않는다. 같은 sha 가 `<sha>.json` 에 글자가 있으면 다시 읽지 않는다.
조각(chunk): `docs.chunk_meta.kind='image'`, `head` = `[그림 3-5 · 214쪽 · 그림 속 글자(글자 인식)]`(설계 §3.5 딱지; specstore 처럼
`head` 에 둔다), 내용 = 캡션 + 그림 속 글자. `start_line=end_line=0`. 경로: 낱개 그림 파일은 `rel`, PDF·pptx 속 그림은 `rel#images`
(재사용이 문서의 조각을 옮겨 적을 때 겹치지 않게).

## 4. `askdb/imgtools.py` (순수 파이썬 + OS 내장 도구; 설치 없음)

```python
class Sniffed(NamedTuple): format: str; width: int|None; height: int|None
def sniff(data: bytes) -> Sniffed | None                        # 머리 바이트만. 모르면 None
def png_decode(data) -> tuple[int,int,int,bytes]|None            # (w, h, channels, 픽셀) 8비트 비인터레이스만
def png_encode(width, height, channels, pixels) -> bytes
def tiles(width, height, max_side, overlap=0.1, max_n=None) -> list[tuple[int,int,int,int]]   # (x,y,w,h)
def crop(data: bytes, bbox: tuple[int,int,int,int], tmp: Path|None = None) -> bytes | None   # PNG 순수, 그 밖은 sips/Windows, 없으면 None
def scale(data: bytes, max_side: int, tmp: Path|None = None) -> bytes | None
def dhash(data: bytes) -> str | None                            # 9×8 회색 해시(PNG만)
def is_flat(data: bytes) -> bool | None                         # 단색(PNG만)
def svg_words(data: bytes) -> tuple[str, list[dict]]            # <text>/<title>/<desc> 글자와 위치
def render_pdf_page(path: Path, page: int, width: int = 1600, tmp: Path|None = None) -> bytes | None   # PNG
def pdf_bitmaps(path: Path, deadline=None, max_pages=5000) -> Iterator[tuple[int, str|None, bytes|None, str|None]]   # (쪽, 확장자, 바이트, 못 꺼낸 이유); 같은 그림은 보이는 쪽마다 한 번씩
def to_png(data, tmp=None) -> bytes | None                      # BMP·TIFF·EMF·WMF → PNG (OS 도구)
def png_scale_up(data, factor) -> bytes | None                 # 정수 배 확대(작은 글자 OCR 용)
def backend() -> 'windows' | 'sips' | None
def pptx_pictures(path: Path) -> Iterator[tuple[int, str, str, bytes]]         # (슬라이드, 확장자('.png'), 그림 이름, 바이트)
def png_font_text(text: str, scale: int = 4) -> bytes           # 합성 PNG(5×7 점 글꼴), 자가 점검·시험용
```

## 5. `askdb/wiki_ocr.py` 확장

```python
class Reading(NamedTuple): text: str; words: list[dict]; width: int|None; height: int|None   # words: {"t","x","y","w","h"} 픽셀
engine.read_words(paths: list[Path]) -> {path: Reading | Failed}     # WinOcr, Tesseract(TSV)
engine.max_side: int                                                  # 한 변 한도(Windows: 엔진 MaxImageDimension)
```
기존 `read(paths) -> {path: str|Failed}` 는 그대로다.

## 6. ingest 연결

`Loader.images: imgstore.Store | None`. `load_sources` 가 끝에서 `read_text` → `rows` → `chunks` 를 차례로 부르고 `imgstore.insert`.
`docs.media` 는 그대로 남는다.

## 7. 조각 1 의 한계와 결정 (읽는 쪽이 알아야 할 것)

- 표준 연결은 `.png .jpg .jpeg .gif .webp .bmp`(기존 `MEDIA_EXT`), PDF 속 비트맵, pptx 슬라이드 그림뿐이다. 낱개 `.svg .tif .emf .wmf`
  파일은 `docs.media` 목록에 없어 아직 연결하지 않았다(재사용 `reuse.py` 가 그 확장자를 어떻게 다루는지 건드리지 않으려고). 도구
  (`Store.add` 의 svg·`to_png`)는 준비돼 있다.
- 반복(장식) 판정은 같은 자리 조건 없이 "5쪽 이상 또는 쪽의 30%" 만 쓴다(PDF 비트맵은 bbox 를 모른다).
- OCR 좌표는 읽은 파일의 픽셀이다. 작은 PNG(긴 변 < 300)는 2~3배 키워 읽고 좌표를 되돌린다. 한 변이 엔진 한도(Windows 약 9,900,
  Tesseract 8,000)를 넘으면 겹친 타일로 읽고 겹친 같은 낱말은 하나로 한다.
- `docs.images/image_facts` 에 source 가 없는 점(§1 주의)은 `scoped.py` 가 처리해야 한다. 지금은 **좁은 사본으로 OCR 글자가 샌다**.
- 미확인(회사 PC): `WinOcr.read_words` 의 낱말 상자, `PIXEL_SCRIPT` 의 convert/gdi/pdf, 한 번의 동기화에서 OCR 시간(1800초 예산).
