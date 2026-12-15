# 설계: PDF를 변환한 HTML 읽기, 그리고 그림을 DB로 만들기

앞 설계: `design-spec-docs.md`(§4 그림), `design-spec-relations.md`, `design-chat-images.md`, `design-wiki-more.md`(§1.2 글자 인식),
`spec-trust` 가지의 `design-spec-trust.md`. 이 문서는 그 위에 얹는다. 이미 있는 것: `specparse.py`(PDF → `Line` → 절·표·그림 캡션),
`specstore.py`(`docs.sections/chunk_meta/xrefs/spec_tables/spec_rows/figures`), `wiki_ocr.py`(Tesseract·Windows 글자 인식),
`backends.image_support`(모델이 그림을 읽는지: 모르면 "아니오"), `agent.picture_content`, `ingest.web_page`(로컬 .html 본문).

## 0. 두 질문의 답

**(1) 변환한 HTML도 분석되나?** 된다. 다만 "변환 HTML"은 한 가지가 아니다. 글자가 글자로 남은 HTML은 PDF와 같은 수준(절·표·쪽 번호)으로
읽을 수 있고, 글자가 그림이거나 글꼴 속 암호가 된 HTML은 **그렇다고 알리고** 글자 인식(OCR)으로 후퇴한다. 원본 PDF는 버리지 않는다(§1.7).

**(2) 그림을 어떻게 DB로?** 세 층으로 쌓는다. 층마다 믿을 수 있는 정도가 다르고, 그 차이를 저장·검색·답에서 끝까지 들고 간다.

| 층 | 만드는 것 | 도구 | 그림이 PC 밖으로 | 기본 |
|---|---|---|---|---|
| L0 목록 | 어느 문서·쪽·위치에 어떤 그림이 있는가, 캡션, 장식 여부 | 순수 파이썬 | 안 나감 | 켜짐 |
| L1 글자 | 그림 속 글자와 그 위치 | Windows 내장 글자 인식(있으면 Tesseract) | 안 나감 | 켜짐 |
| L2 뜻 | 종류별 구조(JSON): 신호·화살표·노드·칸 | 그림을 읽는 모델(회사 모델 경로) | 회사 모델로만 | **꺼짐, 문서별 동의** |

화살표 방향·타이밍 순서 같은 **뜻은 L2 없이는 DB에 없다.** L2는 틀릴 수 있고 사람 전문가가 확인해 주지 않으므로, 기계 대조를 통과해도
"검증됨"이라 부르지 않는다(§3.4).

## 1. PDF를 변환한 HTML — `askdb/htmlpdf.py`

### 1.1 변환기가 만드는 것

| 변환기 | 알아보는 표지 | 글자 | 표 | 그림 |
|---|---|---|---|---|
| **pdf2htmlEX** | `<meta name="generator" content="pdf2htmlEX">`, `#page-container`, `div.pf[data-page-no]`(16진수), `.pc`, 줄마다 `div.t` + `x? y? h? ff? fs? fc?` 클래스 | 줄 단위 절대 위치. 띄어쓰기는 `<span class="_ _3">` 간격. 글꼴은 base64 woff. ToUnicode가 없던 글꼴은 **사용자 영역 문자(U+E000~)** 로 옴. `--fallback` 은 쪽 전체가 그림 | 괘선은 배경 그림, 칸 글자는 흩어진 줄 | **쪽마다 배경 그림 1장**(`img.bi`): 글자를 뺀 모든 선·도형 |
| **poppler pdftohtml** (`-c`) | `div#pageN-div`, `<p style="position:absolute;top:..;left:..">`, `class="ftNN"` | 줄(조각) 단위 절대 위치 | 위와 같음 | 쪽 배경 PNG(`name001.png`), 글자 없음 |
| **Acrobat 내보내기** | 흐르는 `<p>/<h1..>/<table>`, 인라인 style, `name_files/` 또는 `images/` | 문단 | **진짜 `<table>`**(병합 칸 포함, 가끔 틀림) | 그림마다 `<img>` |
| **Word(PDF 열어 웹 저장)** | `xmlns:o="urn:schemas-microsoft-com:office:office"`, `mso-` 스타일, `name.files/` | 문단, 쪽 경계 없음(`page-break-before` 만) | 진짜 `<table>` | `image001.png`, VML + `.emz/.wmz` |
| **LibreOffice(Draw 경유)** | `generator` 에 `LibreOffice` | 절대 위치 문단 | 흩어진 줄 | base64 `<img>` |
| **온라인 변환기·뷰어형**(BuildVu 등) | `div.pageArea`/`section.page`, 쪽 그림 + 투명 글자층 | 숨은 글자층(변환기가 OCR한 것일 수도) | 없음 | **쪽 전체 래스터 1장** |
| **MHTML(.mht/.mhtml)** | `multipart/related`, `Content-Location` | 속 HTML에 따름 | 〃 | base64 파트 |

표지를 못 찾으면 `generic`: 절대 위치 요소가 본문의 60% 이상이면 좌표 길, 아니면 흐름 길(지금의 `website.extract`).
결과의 `agents.skipped`/문서 정보에 **무엇으로 읽었는지 한 줄**(`pdf2htmlEX 형식 · 412쪽 · 좌표 복원`)을 남긴다.

### 1.2 큰 파일을 한도 안에서 읽기

base64 그림이 박힌 한 파일 HTML은 수백 MB가 된다. `HTMLParser` 는 끝나지 않은 태그를 통째로 쥐므로 그대로 먹이면 안 된다.

- **앞단 바이트 훑개**(상태 기계, 1MB 블록): `src="data:image/…;base64,` 와 CSS `url(data:…)` 를 만나면 뒤따르는 base64를
  **흘려 가며** 디코드해 sha256을 계산하고 `<project>/specs/img/<sha>.<ext>` 에 쓴 뒤, 파서에는 `src="askdb-img:<sha>"` 만 넘긴다.
  글꼴 `data:font/…` 는 버린다(§1.6 판정은 글자 쪽에서 한다). 파서가 보는 HTML은 그림을 뺀 수 MB다.
- **한도**(설정 가능, 넘으면 멈추고 이유를 적는다): 파일 1GB, 그림 한 장 디코드 20MB, 문서당 그림 5,000장, 문서당 꺼낸 그림 합 2GB,
  쪽 5,000, 시간 `extract.deadline`. 같은 sha는 한 번만 쓴다. 한도를 넘은 그림은 `status='skipped'`, `why='too_big'`.
- MHTML은 `email` 을 쓰지 않고(통째로 읽는다) 같은 훑개로 경계와 `Content-Location` 을 따라간다.
- **옆 폴더 그림의 안전한 해석**: `src` 를 % 디코드 → 스킴(`http:`, `file:`, `//`), 절대 경로, 드라이브 문자, UNC, NUL은 거절 →
  HTML 파일 폴더에 붙여 `resolve()` → **등록한 폴더의 `resolve()` 밑이 아니면 거절**(심볼릭 링크·`..` 포함) → `ingest` 가 나열한
  파일이어야 하고 머리 바이트가 그림 형식이어야 한다. 원격 주소의 그림은 **가져오지 않는다**(`why='remote'`).

### 1.3 배치 복원 (좌표 길)

1. `<style>` 에서 `.xN{left}`, `.yN{bottom}`, `.hN{height}`, `.fsN{font-size}`, `.ffN{font-family}`, `.wN`, `.pf{width;height}`,
   굵기를 읽어 표로 만든다. 단위(px/pt, pdf2htmlEX의 배율)는 쪽 상자 크기로 정규화. poppler형은 인라인 `top/left` 와 `.ftNN`.
2. 쪽 상자마다 줄을 `specparse.Line` 과 같은 모양(쪽, x, y, 크기, 굵게, 글자)으로 만든다. 간격 span은 폭이 글자 크기의 0.25배를
   넘으면 빈칸. y가 같고(±0.3줄) x가 이어지는 조각은 한 줄. 두 단 배치는 x 분포의 골로 나눠 단 → y 순.
3. **그 뒤는 PDF 길과 같은 코드.** `specparse` 의 머리말·꼬리말 제거(`_clean`), 목차 판정, 절(`_sections`: 책갈피 대신 HTML의
   outline `#outline a` 가 있으면 그것), 표(`_tables/_table`: 칸 위치로 열을 세우고 **신뢰 하한 아래면 표로 만들지 않고 글로 둔다**),
   번호 절차(`_steps`), 그림 캡션(`_figures`)을 그대로 쓴다. 이를 위해 `parse_pdf` 에서 "쪽별 줄 → `Parsed`" 부분을
   `specparse.structure(pages, heights, outline, labels)` 로 떼어 낸다(동작 변화 없음).
4. **쪽 번호**: 쪽 상자의 순번이 PDF 쪽이다(`data-page-no` 는 16진수). 쪽 표기(`iii`, `3-12`)는 지운 꼬리말 띠에서 읽어
   `page_label`. 모든 조각이 `docs.chunk_meta.page` 를 갖는다. 흐름형(Word)에는 쪽이 없다: `page` 는 NULL, 인용은 절 번호로.
5. 제목은 글자 크기·굵기 상위 군집 + 번호 패턴(지금의 `_heuristic`). 흐름형은 `<h1..6>` 과 `<table>` 을 직접 쓴다(`method='html'`).

### 1.4 그림 — 변환 HTML이 주는 가장 큰 이득

변환 HTML에는 **이미 래스터가 된 그림**이 들어 있다. PDF 길에서는 벡터 그림을 그림 파일로 만들 방법이 설치 없이는 없었는데
(§2.6), 이 길에서는 쪽을 렌더링하지 않고 바로 §2의 흐름에 넣을 수 있다. 다만 변환기에 따라 모양이 셋이다.

| 모양 | 판정 | 처리 |
|---|---|---|
| **그림별 `<img>`** (Acrobat·Word) | 쪽(또는 본문 폭)의 85% 미만 | 그대로 그림 1장. 위치·캡션 연결만 하면 됨 |
| **쪽 배경 1장, 글자는 따로** (pdf2htmlEX·poppler) | 쪽 상자를 덮고, 그 위에 HTML 글자 줄이 있음 | 캡션으로 그림 구역을 정해 **그 구역만 오려 낸다**. 구역 안 HTML 글자는 `labels` 로. **그림에는 상자 이름·신호 이름이 빠져 있다**(`labels_separate=true`) |
| **쪽 전체 래스터** (뷰어형·fallback·스캔) | 쪽을 덮고 글자 줄이 없거나 숨은 글자층뿐 | 쪽을 타일로 나눠 OCR. 캡션이 읽히면 구역을 오려 그림으로 |

- **구역**: `specparse._figures` 와 같다. 캡션 줄 위에서 본문 줄 간격이 깨지는 구간. 쪽 좌표 → 그림 픽셀로 비례 변환.
- **캡션·위치 연결**: 흐름형은 `<img>` 바로 앞뒤 형제(`<figcaption>`, `Figure N` 으로 시작하는 문단, `alt`)를, 좌표형은 구역을 준 캡션을
  쓴다. 못 찾으면 캡션 없이 쪽·위치만 저장한다. 한 그림은 `docs.image_uses` 한 줄(쪽, bbox, figure_id)이다.
- **글자가 빠진 배경 그림을 모델에 줄 때**: 그림 + "이 위치에 이 글자가 있다" 목록(0~1 정규 좌표)을 함께 준다. 글자를 그림에 다시
  그려 넣는 일은 설치 없이 못 한다. 짝인 PDF가 있고 쪽 렌더링이 되는 PC(§2.6)에서는 **렌더링한 쪽을 우선**한다(글자가 제자리에 있다).
- **타일**: 긴 변 1,568px 이하, 10% 겹침, 쪽당 최대 6장. OCR은 원 해상도 타일, 모델은 구역 오림을 우선하고 타일은 구역을 못 정했을 때만.
- **같은 그림 걸러 내기**: 디코드한 바이트의 sha256. 같은 sha가 쪽의 30% 이상 또는 5쪽 이상에서 같은 자리에 나오면 장식(로고·워터마크).
  픽셀을 읽을 수 있는 PC에서는 9×8 회색 축소 해시로 "거의 같은" 배경(빈 쪽 배경)도 묶는다.

### 1.5 표

흐름형의 진짜 `<table>` 은 그대로 `docs.spec_tables/spec_rows`(`method='html'`, colspan/rowspan 펼침)에 넣는다. 좌표형은 PDF와 같은
열 세우기라 **PDF보다 나을 것이 없다.** 표가 그림으로만 있으면 §2.2의 "표 그림".

### 1.6 글자가 그림이거나 암호일 때 — 찾아서 말한다

| 증상 | 판정 | 말하는 것 | 후퇴 |
|---|---|---|---|
| 글자 줄이 거의 없고 쪽마다 큰 그림 | 쪽당 글자 < 40자 그리고 쪽 덮는 그림 | "이 HTML은 글자가 그림입니다" | 쪽 타일 OCR(L1). 짝 PDF가 있으면 PDF 글자 |
| 사용자 영역 문자 | U+E000–F8FF·U+F0000~ 비율 > 20% | "이 HTML의 글자는 글꼴 속 암호라 읽을 수 없습니다" | 〃 |
| 글자는 있으나 말이 안 됨 | 사전·영숫자 낱말 비율 < 40%, 또는 쪽 OCR 표본 3쪽과 낱말 겹침 < 30% | "글자가 깨져 있을 수 있습니다" | 표본 쪽이 맞는 쪽을 쓴다 |
| 숨은 글자층 | `opacity:0`/`color:transparent` 글자 + 쪽 그림 | "변환기가 인식한 글자입니다(틀릴 수 있음)" | 글자층을 쓰되 L1과 어긋난 쪽을 표시 |

후퇴한 문서의 조각은 `origin='ocr'` 이고 쪽 번호는 유지된다. 세 경우 모두 **원본 PDF를 같이 등록하라**고 권한다.

### 1.7 권고와 짝 — 결정

**둘 다 등록한다. PDF는 글·표·절·쪽 번호의 원천, HTML은 그림의 공급원.**

- PDF가 원천인 이유: 글자가 암호가 되지 않고, 책갈피·쪽 표기가 있고, 좌표가 변환기의 반올림을 거치지 않는다.
- HTML이 더하는 것: (a) **래스터가 된 그림**(설치·렌더링 없이 L1·L2에 넣을 수 있다), (b) 흐름형의 진짜 `<table>`: PDF 표의
  신뢰도가 하한 아래일 때 대신 쓰고, 둘 다 있으면 **두 번째 증인**(`design-spec-trust` §5.2의 `docs.trust_rows`), (c) PDF가 없을 때의 전부.
- **짝 알아보기**: 같은 등록 폴더 안에서 (1) 이름 줄기가 같다(`dp21.pdf` ↔ `dp21.html` / `dp21/index.html` / `dp21.mht`), 또는
  (2) 쪽 수가 같고 앞 10쪽의 정규화 낱말 지문(5낱말 조각) 자카드 ≥ 0.8. 결과는 `docs.pairs(source, pdf_path, html_path, how, score)`.
- **겹쳐 색인하지 않기**: 짝의 HTML은 글 조각을 만들지 않는다(`docs.files` 에는 남고 `agents.skipped` 에 "dp21.pdf 의 변환본: 그림만 사용").
  HTML의 그림은 쪽 번호로 PDF의 `docs.figures` 에 붙는다(같은 쪽에서 캡션 번호 일치 → 없으면 세로 위치가 가장 가까운 캡션).
  쪽 수가 다르면 짝이 아니고 따로 색인한다. 사람이 문서 정보에서 짝을 풀거나 맺을 수 있다.
- **변환할 때의 부탁**(소유자가 변환기를 고를 수 있다면): 글자를 글자로(쪽 전체 그림 방식 금지), 쪽마다 상자 하나, 그림은 가능하면
  base64가 아닌 옆 파일로, 그림 해상도 150dpi 이상.

## 2. 그림을 DB로

### 2.1 저장

```
docs.images     (image_sha, bytes, width, height, format, file, class, class_by, decoration BOOLEAN,
                 ocr_text, ocr_words, ocr_engine, description, structured_json, schema, model, prompt_rev,
                 read_at, confidence, status, why, checks)                 -- 그림 하나 = sha 하나 (문서와 무관)
docs.image_uses (source, path, image_sha, use_id, page, bbox DOUBLE[], figure_id, section_id, label, caption,
                 origin, labels, labels_separate BOOLEAN, chunk_id)         -- 어디에 쓰였나
docs.image_facts(image_sha, fact_no, kind, name, a, b, label, value_min, value_typ, value_max, unit,
                 cond, seen_in_ocr BOOLEAN, agree)                          -- 구조를 편 줄 (조인용)
```

- `origin`: `file`(폴더의 그림 파일, 지금 `docs.media`) | `html`(§1.4) | `pdf_bitmap` | `pdf_render` | `slide`(pptx) | `chat`.
- `status`: `listed` → `ocr` → `read`(모델이 읽음, 대조 전) → `agreed`(기계 대조 통과) | `conflict` | `failed` | `skipped`.
- `ocr_words`: `[{t, x, y, w, h}]` JSON. `checks`: 대조별 결과 JSON. `docs.figures.image_sha/description/described_by` 는 그대로
  채워 주되(앞 설계와 호환) 원천은 `docs.images` 다. 앞 설계의 `specs/figures.json` 은 만들지 않는다.
- **검색**: `status` 가 `ocr` 이상인 쓰임마다 `docs.chunks` 조각 하나(`chunk_meta.kind='image'`): 첫 줄 딱지(§3.5) + 캡션 + 그림 속
  글자 + 설명 + 구조의 글 풀이. BM25와 임베딩이 다른 조각과 똑같이 잡는다. 장식은 조각을 만들지 않는다.
- **관계**: `image_facts.name` 을 `specrel` 의 이름 해석(레지스터 필드·타이밍 파라미터·절차 단계)에 넣는다. 예: 타이밍 그림의
  `kind='param', name='T3'` ↔ 표의 `T3` 행 ↔ 절차의 "wait T3". 값이 표와 다르면 **표가 이기고** 그림 쪽이 `conflict`.
- **캐시**: 파일 `<project>/specs/img/<sha>.<ext>`(원본·오림)와 `specs/img/<sha>.json`(OCR, 읽기 결과). L2의 키 = sha + 모델 id +
  `prompt_rev` + 종류. 다른 문서·재동기화·전체 빌드에서 같은 그림은 다시 읽지 않는다. 출력은 `redact` 를 거친다.

### 2.2 그림의 종류와 처리

| 종류(`class`) | L0 | L1 글자 | L2 구조(JSON 요지) |
|---|---|---|---|
| `decoration` 로고·선·아이콘 | 건너뜀: 한 변 < 48px, 2KB 미만, 가로세로비 > 20, 반복(§1.4), 단색 | 안 함 | 안 함 |
| `photo` 사진 | 목록 | 함(보통 없음) | `{summary, objects[]}` 2줄. 구조 없음 |
| `screenshot` 화면 | 목록 | **주력** | `{app, summary, fields[{label,value}]}` |
| `scan` 스캔 쪽 | 쪽 타일 | **주력**: 글 조각이 됨(`origin='ocr'`) | 안 함(표·그림 구역만 따로 오려 해당 종류로) |
| `table` 표 그림 | 목록 | 낱말 위치로 열 세우기(`specparse._table` 공유) | `{columns[], rows[[cell]], merged[], unreadable[]}` → `spec_tables`(`method='image'`) |
| `block` 블록도 | 목록 | 상자 이름 | `{components[{id,name,kind}], connections[{from,to,label,dir}]}` |
| `flow` 순서도·상태도 | 목록 | 노드 글자 | `{nodes[{id,text,kind:start|step|decision|end|state}], edges[{from,to,label}]}` |
| `timing` 타이밍 | 목록 | 신호·파라미터 이름 | `{signals[{name,levels[]}], events[{id,signal,edge:rise|fall|change,order}], arrows[{from,to,param}], params[{name,min,typ,max,unit,printed}], conditions[]}` |
| `schematic` 회로도 | 목록 | 부품 번호·핀·네트 이름 | `{parts[{ref,value}], nets_named[]}` **연결은 뽑지 않는다**(§4) |
| `chart` 그래프 | 목록 | 축·범례 | `{title, x{label,unit}, y{label,unit}, series[{name, points[{x,y,approx:true}]}]}` |
| `slide` 슬라이드 그림 | pptx 그림 추출 | 함 | 안의 그림을 위 종류로 다시 판정 |

- **종류 정하기**: (1) 결정적: 크기·반복·OCR 낱말 밀도(면적당 글자), 캡션 낱말(`Timing`, `Flow`, `Block Diagram`, `State`, `Table`,
  `타이밍`, `순서도`…) → `class_by='rule'`. (2) L2를 돌릴 때는 모델이 같은 호출에서 종류를 고르고(열거형) 해당 틀만 채운다 →
  `class_by='model'`. 규칙과 모델이 다르면 `checks.class='differs'` 로 남긴다.
- **틀은 엄격하다**: 모든 항목에 `unreadable` 을 쓸 수 있고, **그림에 인쇄되지 않은 값은 쓰지 않는다**(`printed:false` 는 저장하되 사실로
  쓰지 않는다). JSON이 틀에 안 맞으면 한 번 고쳐 달라 하고, 또 틀리면 `failed`. 모든 이름에 가능하면 0~1 위치 `at:[x,y]`.

### 2.3 L1 글자 인식 — 설치 없이 되는 것

- **Windows**: `wiki_ocr.WinOcr`(PowerShell로 부르는 `Windows.Media.Ocr`). 지금은 글만 돌려준다. **낱말별 사각형**도 내도록 넓힌다
  (엔진이 준다). 한 변 최대 약 10,000px(`MaxImageDimension`) → 타일. **회사 PC에서 아직 확인되지 않았다**: 첫 조각의 수용 기준이다.
- **macOS**: 지금은 PATH의 Tesseract뿐. 내장 Vision(`VNRecognizeTextRequest`)은 pyobjc나 작은 Swift 도우미가 필요해 **설치 승인 대상**.
- **Linux**: PATH의 Tesseract뿐. 없으면 L1 없이 L0·L2.
- **한계(정직하게)**: 낱말 신뢰도 숫자를 주지 않는다. 글자 높이 약 12px 아래는 크게 나빠진다(작은 그림은 2~3배 키워 다시 읽는다:
  §2.6 픽셀 도구가 있을 때). 세로·기운 글자, 위첨자, 윗줄(`RESET#`, `/CS`), `0/O`, `1/l/I`, `_` 가 든 식별자, 16진수에서 틀린다.
  언어 묶음이 없으면 한글을 못 읽는다(`NO_KOREAN`). 그래서 OCR 글자는 "굳은 토큰"의 **증인**이지 정답이 아니다.
- **벡터 그림은 OCR이 필요 없다**: PDF 길과 좌표형 HTML에서 그림 구역 안 글자는 원문 글자다(`labels`). 이것이 가장 강한 증인이다.

### 2.4 L2 그림을 읽는 모델 — `askdb/imgread.py`

- **경로**: `backends.image_support` 가 "예"인 연결만. 질문에 그림 붙이기와 같은 전송(`agent.picture_content`, CLI는
  `cli_claude.picture_input` 과 그 짝)을 쓴다. 채팅과 달리 그림 한 장에 호출 하나, 도구 없음, 출력은 JSON만.
- **회사 모델이 그림을 읽는지 모른다 → 탐침으로 잰다**(`design-spec-trust` §7의 탐침에 한 칸 추가): 정답을 아는 합성 그림 12장(§3.1)을
  보내 종류별 점수를 낸다. 0점이면 표시를 "읽지 못함"으로 되돌리길 권하고 L2 단추를 끈다. 점수는 동의 창에 그대로 보인다
  ("이 모델: 순서도 4/4, 표 3/3, 타이밍 1/3").
- **입력**: 그림(긴 변 1,568px로 맞춤, 픽셀 도구가 없으면 원본; 3MB 초과는 보내지 않음) + 캡션 + 그림을 가리키는 문단 600자 +
  L1 낱말 또는 `labels`(위치 포함) + "이 목록에 없는 이름을 쓰면 `seen:false` 를 붙여라".
- **작업 틀**: 임베딩 작업기와 같은 뒷일(`imgjob`): 줄 세우기, 동시 2, 멈춤·이어하기, 앱을 닫아도 다음에 이어감, 그림마다 결과를
  바로 캐시에 씀(중간에 끊겨도 한 일은 남는다). **동기화가 스스로 L2를 돌리지 않는다.**
- **한도와 동의**: 문서별 단추 "그림 읽기". 누르면 먼저 보여 준다: 대상 N장(장식·중복 제외 뒤), 종류별 수, 예상 토큰(장당 입력
  1,000~1,600 + 출력 300~900, 추정), 예상 시간, **"이 그림들이 <연결 이름>으로 전송됩니다"**, 탐침 점수, 사용권 한 줄(VESA 등
  회원 문서의 전송 판단은 소유자 몫). 기본 한도 문서당 60장·쪽당 4장(설정으로 300장), 넘으면 쪽 범위·절·종류를 골라야 시작된다.
  두 번째 확인 읽기(§3.4)는 따로 켠다(비용 2배라고 적는다).
- **늘어난 것만**: 새 sha만 줄에 선다. 모델이나 `prompt_rev` 가 바뀌어도 자동으로 다시 읽지 않는다("다시 읽기"는 사람이 누른다).

### 2.5 사적 정보·전송

그림은 **고른 회사 모델 연결로만** 나간다. L0·L1은 이 PC를 떠나지 않는다. 원격 그림 주소는 가져오지 않는다. 공유·내보내기는 §3.6.
직접 연결이 사내 주소가 아닌 곳을 가리키면 동의 창이 그 주소를 그대로 보여 준다(판단은 사람).

### 2.6 파일 형식과 픽셀 도구 — `askdb/imgtools.py`

| 형식 | L0(크기·sha) | 글자·구조 | 비고 |
|---|---|---|---|
| png, jpg | 됨(머리 바이트) | L1, L2 | 모델에 그대로 |
| gif | 됨 | 첫 프레임 | 픽셀 도구가 없으면 파일째(모델은 첫 프레임을 본다) |
| webp | 됨 | L2는 그대로. Windows OCR은 WebP 확장이 있을 때만 | 없으면 `why='no_decoder'` |
| bmp, tiff | 됨 | Windows에서 PNG로 바꿔 L1·L2 | 다른 OS는 L0만 |
| svg | 됨 | **모델 없이** `<text>/<title>/<desc>` 글자와 위치(`askdb/svg.py` 재사용). L2는 래스터가 필요해 Windows 밖에서는 안 함 | 글자가 원문이라 OCR보다 낫다 |
| emf, wmf(.emz/.wmz는 gzip) | 머리만 | Windows에서 GDI+(`System.Drawing`)로 PNG → L1·L2. **미확인** | 다른 OS는 목록만 |
| PDF 속 비트맵 | 됨 | JPEG(DCT)·JPX는 그대로 꺼냄, 8비트 회색/RGB Flate는 직접 PNG로 씀(`zlib`), 그 밖은 건너뜀 | pypdf의 `.images` 는 Pillow가 필요해 쓰지 않는다 |
| PDF 벡터 그림 | 캡션·`labels` | 쪽 렌더링이 있어야 L2 | 아래 |

**픽셀 도구(오리기·줄이기·바꾸기)**: Windows는 OCR과 같은 PowerShell 자식에서 `BitmapDecoder`/`BitmapTransform`/`BitmapEncoder`.
macOS는 내장 `sips`. Linux는 없음 → 오리지 않고 통째로 보내며 `checks.coarse=true`. PNG만은 순수 파이썬(`zlib`)으로 오릴 수 있다.

**벡터 그림 쪽 렌더링 — 선택지**

| 길 | 사용권 | 크기 | 설치 | 평가 |
|---|---|---|---|---|
| **변환 HTML의 그림**(§1.4) | 해당 없음 | 0 | 없음 | **1순위.** 소유자가 이미 변환한다. 배경형은 글자가 따로인 점만 주의 |
| **Windows.Data.Pdf**(WinRT, PowerShell) | Windows 내장 | 0 | 없음 | **2순위.** 쪽 → PNG, 구역 오림까지 한 자식에서. OCR과 같은 길이라 같이 확인하면 됨. **미확인** |
| macOS `sips`/Quartz | macOS 내장 | 0 | 없음(pyobjc는 설치 대상이라 쓰지 않음) | `specparse.page_pdf` 로 한 쪽 PDF를 만들고 `sips -s format png`. 개발용 |
| pypdfium2 | Apache-2.0 / BSD-3(PDFium) | 휠 약 3MB | **승인 필요** | 세 OS 같은 결과. 위 둘이 회사 PC에서 안 될 때의 후보 |
| pdfplumber(+pdfminer.six, Pillow, pypdfium2) | MIT / MIT / HPND / 위 | 합 약 15~20MB | **승인 필요** | 표 괘선까지 얻는다(앞 설계의 권장). 그림만 보면 과하다 |
| PyMuPDF | AGPL-3.0 | 약 20MB | — | 쓰지 않음 |
| poppler `pdftoppm` | GPL | — | PATH에 있을 때만 호출 | Linux 후퇴 |

**권장: 새 설치 없이 간다.** 변환 HTML → Windows.Data.Pdf 순. 회사 PC 확인에서 둘 다 막히면 그때 pypdfium2 하나의 승인을 청한다.

### 2.7 채팅에 붙인 그림과의 재사용

`chat_images.Picture`(형식·크기 검사, 3MB·8000px)와 `backends.image_support` 를 그대로 쓴다. 반대 방향도: 붙인 그림의 sha가
`docs.images` 에 있으면 저장된 글자·구조를 질문 앞에 붙여 준다(그림을 못 읽는 모델에서도 답할 거리가 생긴다). 붙인 그림을 DB에
넣는 일은 하지 않는다(대화의 것).

## 3. 사람 없는 품질 고리

### 3.1 합성 시험 그림 — `tests/imgsynth.py`

Pillow는 설치돼 있지 않다 → **PNG를 직접 쓴다**(`zlib` + `struct`): 사각형·선(브레젠험)·화살촉·5×7 점 글꼴. 생성기는 그림과
**정답 JSON** 을 함께 낸다: 순서도(노드 3~12), 블록도, 타이밍(신호 2~5, 파라미터 표기), 표(3×3~12×6), 막대 그래프, 장식, 쪽 배경형.
변환 HTML 시험물도 문자열로 만든다: pdf2htmlEX형·poppler형·Word형·사용자 영역 문자형·쪽 래스터형·base64 300MB 흐름(생성기로 흘림).

### 3.2 각본대로 틀리는 가짜

- **가짜 글자 인식**: 정답 낱말에 정해진 잡음(`0→O`, `_` 빠짐, 낱말 하나 누락, 사각형 어긋남).
- **가짜 그림 모델**: 정답 JSON에 이름 붙은 실수를 하나씩 넣는다: 엣지 누락, 화살표 뒤집힘, 없는 노드 지어냄, min/max 바뀜, 자릿수
  틀림(`100`→`10`), 단위 바뀜, 종류 오판, 행 밀림, 틀 깨진 JSON, 거절, 그림에 없는 값 채움, 캡션만 보고 지어냄.
- **재는 것**: 실수 종류별로 §3.4의 어느 대조가 잡는가(잡음/놓침 표). 수용 기준: 이름·숫자 계열 실수 ≥ 95% 잡음, 틀 실수 100%,
  **방향·누락 계열은 목표를 세우지 않고 잡힌 비율을 그대로 보고**한다. 이 시험은 **우리 대조의 성능**이지 실제 모델의 정확도가 아니다.
  실제 모델의 수치는 탐침(§2.4)만이 준다.

### 3.3 결정적 검사 (모델 0회)

틀 검사, 참조 무결성(엣지의 끝이 있는 노드인가), 순서도의 고아 노드·출구 없는 분기, 타이밍의 `min ≤ typ ≤ max`·단위 열거, 표의
행마다 칸 수, 캡션 번호와 `docs.figures.label` 일치, 종류와 캡션 낱말의 일치.

### 3.4 대조 (등급을 정한다)

| 대조 | 방법 | 떨어지면 |
|---|---|---|
| **굳은 토큰** | 구조의 모든 이름·숫자·단위가 `labels`(원문) 또는 L1 낱말에 있는가(정규화, 5자 이상은 편집 거리 1) | 그 항목 `seen_in_ocr=false`. 숫자는 **사실로 쓰지 않음** |
| **위치** | 이름의 `at` 이 그 낱말 사각형 근처인가 | 표시만 |
| **이웃 글** | 파라미터·필드 이름이 표·본문에 있는가, 값이 표와 같은가 | 다르면 `conflict`, 표가 이김 |
| **두 번째 읽기**(선택) | 같은 그림을 다시 읽혀(다른 프롬프트 순서) 노드·엣지·값을 맞춰 봄 | 한쪽에만 있는 항목은 `agree=false` |
| **되돌려 보기**(선택) | 구조를 ```diagram 원문(글)으로 바꾸고, 모델에게 **원 그림 + 주장 목록**을 주어 주장마다 맞음/틀림/안 보임 | 틀림 항목 `agree=false` |

- 되돌려 보기에서 모델이 비교하는 것은 **글**이다: 다시 그린 그림을 래스터로 만들 도구가 뒷일에는 없다. 다시 그린 ```diagram 은
  화면에서 **원 그림 옆에 나란히** 보여 준다. 전문가가 아니어도 상자 수·화살표 방향의 큰 차이는 눈에 띈다.
- **등급**: 굳은 토큰이 전부 통과하고 (두 번째 읽기 또는 되돌려 보기)에서 어긋남이 없으면 `agreed`("기계 대조 통과"). 그 밖은 `read`
  ("미검증"). `agreed` 도 같은 모델의 같은 착각은 못 잡는다. **"검증됨"이라는 말은 쓰지 않는다.**
- 엣지의 방향은 OCR로 대조할 수 없다. 방향·순서는 두 번 읽어 같을 때만 `agree=true`, 그래도 등급 문구는 "두 번 같게 읽음"이다.

### 3.5 답에서의 인용

- 조각 첫 줄 딱지(모델이 본다): `[그림 3-5 · 214쪽 · 그림 속 글자(글자 인식)]` / `[… · 모델이 읽은 구조 · 미검증]` / `[… · 기계 대조 통과]`.
- 답의 근거 칩: **그림 3-5 · 214쪽 · 모델이 읽음 · 미검증** + 작은 그림(오림). 누르면 원 그림, 다시 그린 ```diagram, 그림 속 글자,
  대조 결과, "그 쪽 열기"(`specparse.page_pdf`).
- `design-spec-trust` 의 사실 칸: 그림에서 온 값은 **원문 표·본문과 일치할 때만** 사실 칸에 들어간다. 그림에만 있는 값은 설명 칸에
  딱지와 함께. 규칙 한 줄을 `TRUST_RULE` 에 더한다: "그림에서 읽은 내용은 그렇게 밝히고, 숫자는 원문에 있을 때만 단정한다."

### 3.6 채팅·위키·공유·내보내기

새 근거 종류 `image` 하나를 `cite.py` 에 더한다. 채팅: 위의 칩. 위키에 답을 옮기면 딱지 문구가 글로 남고 작은 그림은 위키 자산으로
복사할지 묻는다. 공유·내보내기(HTML/PDF/pptx): **딱지 문구는 항상 따라가고, 그림 자체는 기본으로 빼고**(사용권) 사람이 켤 때만 넣는다.
MCP 도구 결과에는 글만.

## 4. 기대 정확도 — 추정이며 측정이 아니다

실제 수치는 회사 모델의 탐침과 §3.2의 표가 준다. 아래는 조각을 계획하기 위한 범위다. 약한 모델은 L2 줄이 절반 아래일 수 있다.

| 종류 | L1 글자(Windows 엔진) | L2 구조(강한 그림 모델) | 쓸 수 있는 곳 |
|---|---|---|---|
| 화면·또렷한 글 | 낱말 95~99%(영문), 한글 조금 낮음 | 요약 수준 | 검색: 좋음 |
| 스캔 쪽(300dpi) | 93~98%, 표·2단에서 순서 깨짐 | — | 검색: 좋음, 표: 나쁨 |
| 그림 속 작은 글자 | 70~90%, 식별자·16진수 정확 일치 60~85% | 이름 90% 안팎 | 이름으로 그림 찾기 |
| 표 그림 | 열 세우기 60~80%(괘선 없으면 더 낮음) | 칸 85~95%(작고 깨끗), 15행 넘으면 행 밀림 | 원문 표의 증인. 단독 사실로는 안 씀 |
| 블록도 | 이름만 | 구성 요소 90%, 연결 70~85% | 구조 설명 |
| 순서도 | 노드 글자 | 노드 90%, 엣지 75~90%, 20노드 넘으면 급락 | 절차 설명, 본문 절차와 대조 |
| 타이밍 | 신호·파라미터 이름 | 이름 90%, 인쇄된 파라미터 70~85%, **전이 순서·인과 화살표 40~70%** | 파라미터 ↔ 표 연결. 순서는 미검증 표시 |
| 회로도 | 부품 번호 일부 | 부품 목록 60~80%, **연결 30~60%: 뽑지 않음** | 부품 찾기뿐 |
| 그래프 | 축·범례 | 인쇄된 숫자는 양호, 곡선에서 읽은 값은 축의 ±5~10% | 경향 설명. 값은 "대략" |

**되지 않는 것**: 인쇄되지 않은 값을 파형에서 재는 일, 회로의 네트리스트, 손글씨, 저해상도 스캔의 작은 첨자, 같은 모델이 두 번
같게 틀린 것을 잡는 일, 사람이 본 것과 같다는 보증. pdf2htmlEX 배경 그림은 글자가 빠져 있어 PDF 렌더링보다 불리하다.
macOS·Linux에서는 설치 없이는 L1이 없을 수 있다. Windows 내장 길(OCR·PDF 렌더링·EMF)은 **회사 PC에서 아직 한 번도 확인되지 않았다.**

## 5. 구현 조각 (4개, 파일이 겹치지 않음)

| # | 조각 | 파일 | 모델 |
|---|---|---|---|
| **1** | **그림 창고 + L0 + L1**: 표 3개, sha 캐시, 장식·중복, 폴더 그림·PDF 속 비트맵·pptx 그림 수집, 낱말 사각형 OCR, 픽셀 도구(오림·타일·PDF 쪽 렌더링), `kind='image'` 조각, 합성 그림 생성기, 회사 PC 자가 점검 한 화면 | `askdb/imgstore.py`, `askdb/imgtools.py`, `askdb/wiki_ocr.py`, `askdb/specstore.py`, `askdb/ingest.py`, `tests/imgsynth.py`, `tests/test_imgstore.py` | 없음 |
| 2 | **변환 HTML**: 훑개, 변환기 판정, 좌표 복원, `specparse.structure` 떼어 내기, 그림 모양 3종과 구역 오림, 글자-그림 판정, 짝 | `askdb/htmlpdf.py`, `askdb/specparse.py`, `askdb/website.py`(로컬 진입점만), `tests/test_htmlpdf.py` | 없음 |
| 3 | **L2 읽기와 대조**: 틀, 뒷일, 탐침, 결정적 검사, 굳은 토큰·이웃 글·두 번째 읽기·되돌려 보기, `image_facts` → `specrel` | `askdb/imgread.py`, `askdb/imgcheck.py`, `askdb/imgjob.py`, `askdb/specrel.py`, `tests/test_imgread.py` | 가짜 모델 |
| 4 | **보이기**: 동의 창·진행·멈춤, 근거 칩과 나란히 보기, 문서 정보의 짝·판정 한 줄, 공유·내보내기 규칙 | `askdb/web_images.py`, `askdb/cite.py`, `askdb/share.py`, `askdb/static/…` | 없음 |

순서: 1 → (2, 3 나란히) → 4. 조각 2는 조각 1의 `imgstore.add(bytes|path, use)` 와 `imgtools.crop` 만 부른다. 조각 1이 `ingest.py` 를,
조각 2가 `specparse.py`·`website.py` 를 가진다(조각 2의 HTML 진입은 `ingest.web_page` 가 이미 부르는 `website` 쪽에 둔다).

**먼저 만들 한 가지: 조각 1.** 모델도 설치도 없이 "그림이 어디 있고 그 안에 무슨 글자가 있는지"가 검색되고, 뒤의 모든 것(HTML의 그림,
L2, 대조의 증인)이 이 창고 위에 선다. 그리고 가장 큰 미확인 가정(Windows 내장 OCR·PDF 렌더링이 회사 PC에서 도는가)을 맨 먼저
깬다: 자가 점검 화면이 합성 그림 3장을 읽고 한 쪽을 렌더링해 "됨/안 됨과 이유"를 보여 준다. 안 되면 §2.6의 승인 요청으로 간다.

## 6. 열린 결정 (소유자)

1. 변환기가 무엇인지(§1.1): pdf2htmlEX류면 그림에 글자가 빠진다. 표본 HTML 하나를 등록해 판정 한 줄을 먼저 본다.
2. L2를 어느 연결로 돌릴지와 회원 사용권 문서의 그림 전송 여부(§2.4 동의 창).
3. 회사 PC 자가 점검이 실패하면 pypdfium2(약 3MB, Apache-2.0/BSD-3) 설치 승인 여부.
4. 공유·내보내기에 그림 자체를 넣는 기본값(지금 설계: 뺌).
