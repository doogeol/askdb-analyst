# 스펙 신뢰 조각 1 계약 (조각 2~4가 기대는 모양)

설계: `design-spec-trust.md`. 이 파일은 조각 1(`askdb/spectrust.py`, `askdb/specquiz.py`)의 **고정된 함수 서명과 자료 모양**이다.
모델은 부르지 않는다. 모든 값은 JSON 으로 직렬화되는 dict/list/str/int/float/bool/None.

## spectrust.py
```python
@dataclass(frozen=True) class Fact: kind; value; span: tuple[int,int]; raw: str
# kind -> value
#  addr   (lo, hi)               0x600 = 600h = 00600h -> (1536,1536); 00700h-0070Fh -> (1792,1807)
#  bits   (hi, lo)               [3:2] = bits 3:2 = 비트 3:2 -> (3,2); bit 3 -> (3,3)
#  value  (int, digits|None)     001b -> (1,3); 01h -> (1,2); "= 1" -> (1,None)
#  qty    (amount, dim)          기본 단위(초 s, Hz, bps, V, A, %)의 수. 200 us = 200µs = 0.2 ms -> (0.0002,'s')
#  name   str (대문자)            UPPER_NAME(밑줄 포함) + 인자 names 로 준 이름
#  loc    (sub, str)             ('sec','3.5.1.2') ('table','2-14') ('fig','3-5') ('page','212')
#  ver    str                    'v1.4' 'version 1.4' '개정 1.4' -> '1.4'
#  level  'must'|'should'|'may'|'mustnot'
#  access 'RO'|'RW'|'WO'|'W1C'|'RC'
def facts(text: str, names=()) -> list[Fact]
def quoted(quote: str, source_text: str) -> bool        # 정규화한 부분 문자열 (공백·줄바꿈 하이픈·따옴표·대시 정규화, 대소문자 구분, '…' 로 이은 조각은 차례대로)
@dataclass class Claim: idx:int; text:str; cites:list[tuple[str,int]]  # ('n',2) | ('F',3)
                        facts:list[Fact]; quotes:list[str]; item:int|None  # 번호 목록의 번호
def claims(text: str, names=()) -> list[Claim]          # 문장·목록 항목·표 행 하나가 주장 하나. 끝의 [n] {Fn} 은 cites
def verify(con, answer_text: str, evidence: list[dict], frame: dict|None, scope) -> dict   # Verdict
def merge(verdict: dict, judgements: dict|None) -> dict # 새 Verdict (입력 불변)
def mutate(claim, con, seed: int) -> list[Planted]
def hook(project, hub, ask, answer) -> dict             # {"trust": Verdict} 또는 {}
```
- `con`: 읽기 전용 duckdb 연결(창고). `scope`: `None`(전부) 또는 `[(source, path), ...]`.
- `evidence`: `cite.bind` 항목 그대로 `{"n","kind":"doc"|"ref"|"sql","source","path","lines","text","spec"?}`. `sql` 항목은 `"text"`(결과 표 글)가 있으면 근거 (b)에 든다.
- `frame`: 조각 3의 답 틀 `{"rows":[{"id":"F1","kind":"reg|field|edge|step|term|fixed|figure","text":str,"source","path","page","section","key","quote","agree":"high|mid|low|judged|unresolved"|None}]}` 또는 `None`.
  `{Fn}` 인용의 글 = `text + " " + quote`.

### Verdict
```
{"claims":[{"idx","text","cites":[["n",1]],"mark":"bad"|"warn"|"part"|"ok","folded":bool,
            "reasons":[str], "checks":[{"name":"C1".."C9","title":"인용","ok":True|False|None,"level":"bad"|"warn"|None,"note":str}],
            "passed":["인용","토큰",...], "fixed_cites":[[2,4]], "added_cite":int|None, "judge":{"j1":[...],"j2":[...]}|None}],
 "additions":[{"kind":"C8","text":"빠진 선행 조건 보탬: FOO_CAP=1","source","path","key","page","quote"}],   # 사실 칸에 보탤 것
 "text": 인용을 고치거나 보탠 답 글,
 "counts":{"ok":n,"part":n,"warn":n,"bad":n},
 "mode":"det"|"cross"|"same"|"off",   # det: 아직 모델 판정 없음
 "label":"결정적 검사만 · 사람 확인 없음", "passed":[...], "invalid_findings":[...], "models":[...]}
```
- `mark`: `ok` ✔(모델 판정까지 통과) · `part` ✔(일부: 이유가 `reasons`) · `warn` ⚠ · `bad` ✘(`folded` 가 true, 접어 보임).
- `verify` 만 거친 결과는 `ok` 가 없다(`part`, 이유 `결정적 검사만`). 라벨에는 항상 `사람 확인 없음`.

### merge 입력 `judgements`
```
{"state":{"mode":"cross"|"same"|"off","models":["Y","Z"],"answer_model":"X"},
 "j1":{ "<claim idx>":[{"model":"Y","verdict":"S"|"N"|"U"|"void","quote":str,"text":str|None,"valid":bool|None}, ...] },
 "j2":[{"model":"Y","idx":<claim idx>|None,"kind":"wrong"|"missing"|"assumption","quote":str,"text":str|None,"valid":bool|None,"note":str}]}
```
`valid` 가 None 이고 `text`(그 판정이 본 원문)가 있으면 merge 가 `quoted` 로 직접 판다. 인용문이 무효인 `S` 는 `void`, 무효인 `N`·지적은 세지 않는다. 결정적 ✘ 는 그대로.

### Planted (T3)
`Planted(kind:'hex'|'bit'|'subject'|'cond'|'quote'|'level', text:str, original:str, check:str, expect:'caught')` — `text` 를 `verify` 에 넣어 `⚠/✘` 또는 `additions` 가 나와야 "잡음".

## specquiz.py
```python
@dataclass class Item: id, kind, question, gold:list[str], none:bool, source, path, section, section_sha, page, quote, key, route, level, routes:dict
def create(con) -> None                                  # docs.trust_rows 표 + 매크로(sql/spectrust.sql)
def witnesses(con, source, path) -> None                 # W1~W4 -> docs.trust_rows(source,path,kind,key,agree,witnesses,reason)
def generate(con, source, path) -> list[Item]            # R1 (결정적, 같은 PDF 같은 문항)
def gold(items, routes) -> tuple[list[Item], list[Item]] # routes {item_id: {"R2": gold_list|None, "R3": gold_list|None}} -> (gold, unresolved)
def grade(item, answer_text, verdict=None) -> dict
def report(project, doc) -> dict
def run(project, doc, tier, ask=None, judge=None, on_progress=None) -> dict
```
정답 문법(`Item.gold` 의 토큰): `reg:00170h=NAME` `field:00170h[3:2]=NAME` `val:NAME=01b[=뜻]` `acc:NAME=RW` `reset:NAME=0` `order:A<B<C` `next:A>B` `pre:A<-B` `rev:NAME>=1.4` `excl:A!B` `time:NAME=200us` `sec:§3.5` `def:TERM=풀이` `none:<글>`.
`Item.kind` ∈ `addr name bits acc reset value next order time prereq rev excl loc term none`.
