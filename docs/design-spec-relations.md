# 설계: 스펙의 레지스터·시퀀스 상관관계를 정확히 해석하기

앞 설계 `design-spec-docs.md`(이하 "앞 설계")의 다음 단계다. 앞 설계가 만든 것(절 `docs.sections`, 묶음 `docs.chunk_meta`,
표 행 `docs.spec_rows`, 참조 `docs.xrefs`, `docs.section()`·`docs.register()`, 쪽 열기, `SPEC_RULE`)은 반복하지 않고 그 위에 쌓는다.
**앞 설계의 조각 1·2(파서·저장)가 먼저 들어와 있어야 한다.**

## 0. 문제
소유자: "eDP 스펙은 시퀀스나 레지스터 셋팅을 하면 상관관계가 복잡해서, 이런 걸 정확하게 해석해줘야 한다."

조각 하나를 인용하는 답이 틀리는 이유는 사실이 **여러 곳에 나뉘어** 있기 때문이다. 제어 비트의 뜻은 레지스터 표에, 그 비트를
써도 되는 조건은 능력(capability) 레지스터 설명에, 쓴 뒤 무엇을 기다리는지는 절차 절에, 시간은 타이밍 그림에, "eDP v1.4 이상에서만"은
각주에 있다. 검색은 이 가운데 한두 곳만 건진다. 필요한 것은 **글 조각 옆에 놓인 관계 표**와, 모델이 그것을 따라가도록 강제하는 규칙,
그리고 맞는지 숫자로 재는 채점기다.

## 1. 원칙
1. **관계 표는 색인이고 근거는 원문이다.** 모든 행은 `section_id, page, line, quote`(원문 그대로 200자 이내)를 가진다.
   quote가 그 절 글의 부분 문자열이 아니면 저장하지 않는다. 답의 근거는 quote가 가리키는 원문이다.
2. **출처와 상태를 섞지 않는다.** `origin`(누가 뽑았나: `table|steps|pattern|model|person`)과
   `status`(`proposed|confirmed|rejected|stale`)를 따로 둔다. 확정 안 된 것도 쓰되 답에 표시한다.
3. **모르면 간선을 만들지 않는다.** 이름이 표의 필드로 풀리지 않으면 간선 대신 `docs.rel_issues` 에 한 줄. 틀린 간선은 없는 간선보다 나쁘다.
4. **모델 없이 되는 것을 먼저.** 1단계(결정적 추출 + 매크로 + 시퀀스 점검 + 추출 채점)는 모델 호출 0회다.
5. **사람의 확정은 창고 밖에 산다.** 창고는 다시 만들어지므로 확정·고침·버림은 `<project>/specs/relations.json` 에 두고 빌드 때 다시 입힌다.
6. 앞 설계 원칙 그대로: `docs.chunks` 불변, 모든 새 표는 `source, path` 로 시작, 모델 도구는 `run_sql` 뿐(새 기능은 SQL 매크로).

## 2. 관계 모델 (창고의 새 표)
```
docs.regs        (source, path, reg_key, addr_lo BIGINT, addr_hi BIGINT, name, size_bytes, access, block,
                  section_id, page, line, quote, origin, status, confidence)
docs.fields      (source, path, field_key, reg_key, bit_hi, bit_lo, name, access, reset, reserved BOOL, descr,
                  rev_min, section_id, page, line, quote, origin, status, confidence)
docs.field_values(source, path, field_key, value BIGINT, value_text, meaning, reserved BOOL, page, line)
docs.procs       (source, path, proc_key, name, section_id, page_from, page_to, n_steps, origin, status)
docs.proc_steps  (source, path, proc_key, step_no, label, parent_no, actor, action, reg_key, field_key, target_text,
                  value_text, value BIGINT, timeout_text, timeout_us BIGINT, cond, on_fail, text,
                  page, line, origin, status, confidence)
docs.edges       (source, path, edge_key, kind, from_kind, from_key, to_kind, to_key, cond, rev_min,
                  section_id, page, line, quote, origin, status, confidence)
docs.rel_issues  (source, path, issue_no, kind, subject, message, section_id, page, line)
```

- **키는 내용에서 만든다**(재추출해도 같게): `reg_key` = `r:00600`(시작 주소 5자리 16진), `field_key` = `r:00600[2:0]`,
  `proc_key` = `p:3.5.1.2`(절 번호), 단계는 `proc_key + step_no`, `edge_key` = `kind|from_key|to_key` 의 sha1 앞 12자.
- `access` 는 정규화한 값 하나: `RO|RW|WO|W1C|RC`(읽으면 지워짐)`|RWS`(sticky)`|RSVD|?`. 원문 표기는 quote에 남는다.
  Source/Sink별로 권한이 다르면(DPCD 표의 흔한 꼴) `access` 는 Source 기준, 다른 쪽은 `descr` 에 원문 그대로.
- `actor`: `source|sink|either|?`. `action`: `write|read|poll|wait|check|other`. 해석하지 못한 단계는 `other` 로 두고 `text` 는 항상 원문 전체.
- `timeout_us` 는 숫자+단위(`400 us`, `10 ms`)일 때만. `T3`, `tPSR_exit` 같은 기호면 `timeout_text` 만 채우고 숫자는 비운다(그림에 있을 수 있음).
- `edges.kind`:

| kind | 뜻 (from → to) | 예 |
|---|---|---|
| `gated_by` | from 필드는 to 필드가 조건(`cond`)일 때만 유효/쓸 수 있음 | 제어 비트 → 능력 비트 `=1` |
| `enables` | from 을 쓰면 to 기능·필드가 살아남 | enable 비트 → 그 기능의 설정 필드 |
| `status_of` | from 은 to 의 결과·준비 상태를 알림 | status 비트 → enable 비트 |
| `requires_rev` | from 은 `rev_min` 이상에서만 (to 는 개정 레지스터) | `eDP_DPCD_REV ≥ 1.4` |
| `mutually_exclusive` | 둘을 함께 켤 수 없음 | PWM 모드 ↔ AUX 모드 |
| `follows` | from(절차·단계)은 to 뒤에 와야 함 | PSR 진입 → 링크 트레이닝 완료 |
| `see_also` | 원문이 서로 가리킴(뜻 없음) | `see Section 3.5` |

- `confidence` 는 확률이 아니라 **출처 등급의 숫자 표기**다: 사람 확정 1.0 · 표 0.9 · 양끝이 풀린 문장 규칙 0.7 · 모델+검증 통과 0.6 · 모델 단독 0.4.
  정렬·필터용이고, 실제 정확도는 §6의 채점이 잰다.
- `scoped._strip` 목록에 7개 표를 더한다(좁힌 사본에서 다른 소스의 행 0개).

## 3. 추출
### 3.1 결정적 추출 (모델 없음, 1단계)
입력은 앞 설계의 `Parsed`(표·절차 묶음·절)다. 순수 함수 `specrel.extract(parsed) -> Rel`.

**(a) 레지스터와 필드 — `spec_rows` 에서.**
- 열 역할은 머리 행 글로 정한다: `address|addr|offset` → 주소, `definition|name|description|field` → 정의, `read/write|access|type|r/w` → 권한,
  `bit(s)` → 비트, `default|reset` → 초기값. 주소 열을 못 찾은 표는 레지스터 표가 아니다(건너뜀).
- 주소가 있는 행 = 레지스터. 범위 행(`00700h–0070Fh`)은 한 행으로 두고 `addr_hi` 를 채운다. 이름은 정의 칸 첫 줄의 대문자·밑줄 식별자.
- 필드는 두 꼴을 모두 읽는다: 비트 열이 따로 있는 표(행마다 `7:4`), 그리고 **정의 칸 안에 적힌 꼴**
  (`Bits 4:0 = MAX_LANE_COUNT`, `Bit 7 = ENHANCED_FRAME_CAP`). 그 아래 줄의 `00h = …`, `1 = …`, `010b = …` 은 `field_values`.
  `RESERVED`/`Reserved` 는 `reserved=true`. 값 줄의 `Reserved`/`All other values` 도 표시한다.
- 권한 낱말: `Read Only|RO`, `Write Only|WO`, `Read/Write|R/W|RW`, `Write 1 to clear|W1C|R/WC`, `Clear on read|RC`, `sticky`.
- 쪽을 넘는 표는 앞 설계가 이미 한 표로 잇는다. 주소 칸이 빈 행은 바로 위 레지스터의 계속으로 본다.

**(b) 절차 — `kind='steps'` 묶음에서.** 묶음 하나가 절차 하나(이름 = 절 제목). 단계마다:
- `label` 은 원문 번호(`3`, `3.a`), `step_no` 는 1부터의 순번, 들여쓴 하위 단계는 `parent_no`.
- 행위자: `Source|DPTX|TX|host` / `Sink|DPRX|RX|panel|TCON` 이 주어 자리에 오면. 없으면 `?`.
- 동작: `write|set|clear|program` → write, `read` → read, `poll|until|wait for … to be` → poll, `wait|delay|after at least` → wait,
  `verify|check|confirm` → check. 그 밖은 other.
- 대상: 단계 글에서 16진 주소 또는 (a)의 이름 사전과 **정확히 일치하는** 식별자. 사전에 없으면 `target_text` 만 채우고 `rel_issues` 에 `unresolved`.
- 값(`to 1`, `= 01h`, `with 0x21`), 시간(위 규칙), 조건(문장 머리의 `If …,`/`When …,` 절 — 해석하지 않고 글 그대로 `cond`), 실패 분기(`otherwise`/`else` 뒤 — `on_fail`).

**(c) 간선 — 문장 규칙.** 필드 설명과 단계 글에서, **양끝이 모두 사전의 필드로 풀릴 때만** 만든다.
- `requires_rev`: `eDP v1.4( or higher)`, `DPCD r1.2`, `…_REV ≥ 14h`, `(eDP v1.5)` 꼬리표. 개정 숫자가 설명에 있으면 `fields.rev_min` 도 채운다.
- `gated_by`: `valid only (when|if) X …`, `only (when|if) X (is set|= 1)`, `shall be ignored (when|unless) X`, `applicable only when X`, `if X is cleared, this field …`.
- `status_of`: 권한이 RO/W1C/RC 이고 설명이 `indicates|status of|result of` + 이름. `enables`: `enables|when set, … X` + 이름.
- `mutually_exclusive`: `shall not be (set|enabled) (simultaneously|at the same time)`, `either … or … but not both`.
- `follows`: 한 절차 안의 단계 n → n+1(`origin='steps'`, 조건 분기는 `cond`), 절차 사이는 `after (completing|successful) <절 제목|Section n>`, `prior to`, `before`.
- `see_also`: 필드·단계가 든 조각의 `docs.xrefs`.
- 한 문장에 이름이 셋 이상이면 규칙이 방향을 틀리기 쉽다 → 간선을 만들지 않고 `rel_issues` 에 `ambiguous`(모델 추출과 검토 화면의 후보가 된다).

**(d) 교차 점검 (추출 직후 항상, 결과는 `rel_issues`).** 단계가 가리키는 레지스터·필드가 표에 있는가 · 필드 비트 범위가 레지스터 크기 안이고
서로 겹치지 않는가 · 값이 비트 폭에 들어가는가 · 단계가 RO 필드에 쓰는가 · `gated_by` 가 순환하는가 · 같은 주소가 두 표에서 다른 이름인가 ·
`requires_rev` 의 개정 값이 문서에 나오는 개정 목록 안인가. 점검에 걸린 행은 지우지 않고 `status='proposed'` 로 두며 검토 큐의 맨 위에 올린다.

### 3.2 모델 보조 추출 (3단계, 기본 꺼짐, 문서별 동의)
결정적 규칙이 못 읽는 산문("…the Source shall first ensure that …")을 위한 것이다.
- **단위는 절.** 보낼 절은 프로그램이 고른다: 사전의 이름·주소가 2개 이상 나오고, 규범 낱말(`shall|must|only|before|after|until|unless`)이 있고,
  §3.1이 `ambiguous`/`unresolved` 를 남겼거나 간선을 0개 만든 절. 표만 있는 절·목차·용어 절은 보내지 않는다.
- **입력**: 절 글(줄 번호 붙임) + 그 절에 나온 이름의 사전(`field_key, 이름, 비트, 권한`) + §2의 kind 표. 다른 절의 글은 주지 않는다.
- **출력은 JSON 스키마 하나뿐**: `{"edges":[{kind, from, to, cond, rev_min, line, quote}], "steps":[{label, actor, action, target, value, timeout, cond, line, quote}]}`.
  `from/to/target` 은 **준 사전의 키만**. 스키마 밖 필드·사전에 없는 키·절 글에 없는 quote(공백 정규화 뒤 부분 문자열 검사)는 프로그램이 버린다.
- **검증 두 겹**: ① 프로그램 — quote 대조, 사전 대조, §3.1(d) 교차 점검. ② 두 번째 호출 — 다른 프롬프트로 "이 문장이 이 관계를 말하는가:
  예/아니오/모르겠음"만 묻는다(추출 프롬프트·첫 답은 주지 않음). `예` 만 남고 confidence 0.6, 두 번째 호출을 건너뛴 것은 0.4.
  같은 모델의 재확인은 같은 오독을 반복할 수 있다 — 그래서 모델 출신은 사람이 확정하기 전까지 `proposed` 다.
- 결정적 추출과 같은 `edge_key` 가 나오면 결정적 쪽을 남긴다. 반대 방향·다른 kind 로 충돌하면 둘 다 `proposed` + `rel_issues: conflict`.

### 3.3 확정·증분·캐시
- **결정 파일** `<project>/specs/relations.json`: `{키: {decision: confirmed|rejected|edited, edit: {...}, section_sha, at}}`.
  빌드 때 추출 결과 위에 입힌다. `edited` 는 사람이 고친 값이 추출값을 덮고 `origin='person'`.
- 확정 당시의 `section_sha`(절 글 sha256)와 지금이 다르면 `status='stale'` — 쓰기는 하되 "원문이 바뀜, 다시 확인"으로 큐에 돌아온다.
- 결정적 추출은 파일 단위로 앞 설계의 파싱 캐시에 얹힌다(파일·파서 판·추출기 판 `RELX` 가 같으면 0회).
- 모델 추출 캐시 `<project>/specs/relations-cache.json`: 키 = `section_sha + RELX + 모델 id + 프롬프트 판`. 개정판 PDF로 바꿔도
  글이 같은 절은 다시 보내지 않는다. 동기화가 모델 추출을 자동으로 돌리는 일은 없다.

## 4. 답하기
### 4.1 매크로 (모델은 `run_sql` 로 부른다. 새 도구 없음)
```sql
SELECT * FROM docs.reg('00600h');            -- 또는 'SET_POWER'. 레지스터 1행 + 필드 + 값 + §·쪽·status
SELECT * FROM docs.field('PSR_ENABLE');      -- 필드, 값 뜻, 직접 간선(들어오는 것·나가는 것)
SELECT * FROM docs.deps('PSR_ENABLE');       -- 이 필드를 쓰기 전에 참이어야 하는 것 전부 (닫힘, 깊이·경로 포함)
SELECT * FROM docs.affects('SET_POWER');     -- 반대 방향: 이것을 바꾸면 뜻·유효성이 달라지는 것
SELECT * FROM docs.proc('link training');    -- 절차의 단계 순서대로: label, actor, action, 주소[비트], 값, 시간, 조건, §·쪽
SELECT * FROM docs.proc_chain('PSR entry');  -- 선행 절차(follows 닫힘, 위상 순서) + 각 절차가 쓰는 필드의 deps 합집합
SELECT * FROM docs.check_seq('eDP', '[...]');-- §4.4
```

- `docs.deps`/`affects`/`proc_chain` 은 `WITH RECURSIVE` 다. `gated_by`·`requires_rev`·`mutually_exclusive`·`follows` 를 따라가고
  `see_also` 는 따라가지 않는다. 순환·폭주 방지: 경로 목록에 이미 있는 키는 다시 넣지 않고, 깊이 6·결과 200행에서 멈추며 멈췄으면 마지막 행에 `truncated=true`.
- 모든 결과 행에 `status`, `confidence`, `section`, `page`, `quote` 가 있다. `rejected` 는 어디에도 나오지 않는다.
- 문서 인자를 안 주면 이름이 걸리는 모든 스펙에서 찾고 `path` 열로 구분한다(eDP와 DP 본문이 같은 주소를 다르게 정의할 수 있다).

### 4.2 프로그램이 미리 붙이는 것: 관계 카드
`find_snippets` 가 질문에서 주소·필드 이름·절차 이름(`docs.procs.name` 과 BM25 1위 절)을 찾으면 조각 **앞에** 카드를 붙인다(앞 설계의 "정확 일치 선조회" 자리).
카드 = 레지스터와 필드 표, 깊이 1의 간선, 절차면 단계 전부, 그리고 **"더 깊은 선행 조건 N개 — `docs.deps(...)` 로 읽어라"** 한 줄.
깊이 1을 모델의 성의에 맡기지 않기 위해서다. 한도 4,000자, 넘으면 `confirmed` 먼저·등급 높은 순으로 자르고 잘렸다고 적는다.

### 4.3 프롬프트 규칙 `REL_RULE` (카드가 붙었을 때만 넣는다)
> 레지스터·시퀀스 질문의 답은 다음을 지킨다. ① 주소·비트 범위·값은 `docs.reg`/`docs.field`/카드에 **적힌 그대로** 쓴다(`00600h[2:0] = 001b`).
> 기억으로 주소나 비트를 쓰지 않는다. ② 무엇을 쓰라고 답하기 전에 `docs.deps` 로 선행 조건을 읽고, **선행 조건 → 순서 있는 단계 → 확인(읽기·폴링·시간)**
> 차례로 적는다. 절차는 `docs.proc`/`docs.proc_chain` 의 순서를 바꾸거나 합치지 않는다. ③ 모든 문장 끝에 `(§절, N쪽)`. 붙일 수 없는 문장은 쓰지 않는다.
> ④ `status` 가 `proposed`/`stale` 인 사실은 그 자리에 "(미확정)"을 붙인다. ⑤ 조건이 패널의 능력 값에 달려 있으면 갈래를 나눠 적는다
> ("`X_CAP`=1 이면 …, 0 이면 스펙상 쓰면 안 됨"). ⑥ 스펙이 정하지 않은 것(시간이 기호뿐, 값이 구현 정의, 그림에만 있음)은 **"스펙에 명시 없음"**
> 이라고 따로 적는다. ⑦ 간선이 없거나 `rel_issues` 가 걸린 대상은 "확인하지 못했다"고 답하고 읽어야 할 절을 가리킨다. 일반 지식으로 메우지 않는다.

**답 뒤 점검(프로그램, 모델 없음).** 답 글에서 16진 주소·`[h:l]` 범위·`이름=값` 을 정규식으로 뽑아 그 질문의 스펙 표와 대조한다. 창고에 없는 주소,
그 레지스터에 없는 비트 범위, 예약 값이면 답 아래에 **"창고에서 확인되지 않은 값: 0070Ah[3]"** 을 붙인다. 답을 고치지는 않는다(사람에게 알린다).
이 점검이 §6의 "근거 없는 주장률"과 같은 코드다.

### 4.4 시퀀스 점검 `docs.check_seq`
사람이 쓴 레지스터 접근 순서를 스펙과 대조한다. 입력은 JSON 배열
(`[{"op":"w","addr":"0x600","value":"0x01"},{"op":"r","addr":"0x202"},{"op":"wait","us":400}]`). 채팅에서는 모델이 사람의 글을 이 꼴로 옮겨
부르고, 탐색기(§5)에는 `W 600 01` / `R 202` / `WAIT 400us` 줄을 그대로 붙여 넣는 칸이 있다(모델 없이 같은 매크로). 선택 인자 `rev`, `caps`(능력 레지스터 값).

| 점검 | 근거 | 결과 등급 |
|---|---|---|
| 모르는 주소 | `regs` 에 없음 | 확인 못 함 |
| 예약 비트에 0 아닌 값, 예약 값 | `fields.reserved`, `field_values.reserved` | 위반 |
| RO 필드에 쓰기 | `access` | 위반 |
| 꺼진 기능에 쓰기 | `gated_by`: `caps` 를 주면 판정, 안 주면 "능력 `X`=1 이어야 함(미검증)" | 위반 / 조건 |
| 개정 | `rev_min` > `rev` | 위반 (`rev` 없으면 조건) |
| 함께 켤 수 없음 | `mutually_exclusive` 양쪽이 순서 안에서 켜짐 | 위반 |
| 순서 | 순서 안의 쓰기를 가장 많이 겹치는 절차의 단계에 맞춰 놓고, 뒤집힌 쌍 | 위반 |
| 빠진 단계·폴링·대기 | 맞춘 두 단계 사이에 절차의 `read/poll/wait` 가 있는데 순서에 없음, 대기가 `timeout_us` 보다 짧음 | 누락 |

- 간선·단계가 `proposed` 면 등급 옆에 "(미확정 근거)". 모든 결과 행에 §·쪽·quote.
- 마지막 행은 항상 요약이다: **"걸린 것이 없다는 것은 스펙에 맞다는 뜻이 아니다. 대조한 규칙 N개, 모델에 없는 레지스터 M개."**
- 구현은 SQL 하나(`askdb/sql/specseq.sql`). 채팅과 화면이 같은 매크로를 부른다(두 벌 만들지 않는다).

## 5. 화면 (작게)
**스펙 탐색기** `/spec` (자료 목록의 스펙 문서에서 들어감). 세 탭.
- **레지스터**: 왼쪽은 주소순 목록(주소·이름·권한, 검색 칸, 주소 블록별 접기). 오른쪽은 고른 레지스터의 8칸 비트 띠(필드 이름, 예약은 빗금),
  필드별 값 표, "이것이 필요로 하는 것"/"이것에 달린 것" 두 목록(간선 kind · 상대 · 조건 · 상태 칩 · `§3.5 · 212쪽` → 쪽 열기).
- **절차**: 절차 목록 → 단계 표 + 기존 ```` ```diagram ```` flowchart 로 그린 흐름. 프로그램이 단계에서 소스를 만든다: 마디 = `3. W 00102h TRAINING_PATTERN_SET=1 (212쪽)`,
  `cond` 가 있는 단계는 마름모와 예/아니오 가지, `on_fail` 은 되돌아가는 화살표. 60단계 초과는 하위 단계를 접는다(`diagram.MAX_NODES` 200).
  "위키에 넣기"는 그 diagram 블록과 단계 표를 복사한다.
- **시퀀스 점검**: §4.4의 붙여 넣기 칸과 결과 표.

**검토 큐** `/spec/review`. 한 번에 하나: 왼쪽에 뽑힌 항목(kind·양끝·조건·값 — 고칠 수 있음)과 quote, 오른쪽에 그 쪽(앞 설계의 한 쪽 PDF)과
그 줄의 원문 글. 단추 `확정`·`고쳐서 확정`·`버림`·`건너뜀`(단축키 1·2·3·4). 순서: 교차 점검에 걸린 것 → 핵심 절(§6.3) → 모델 출신 → 나머지.
"이 표 전체 확정"은 `origin='table'` 이고 점검에 안 걸린 레지스터·필드에만 있다(간선·모델 출신은 하나씩). 머리에 "확정 312 / 제안 1,840 / 원문 바뀜 6".

하지 않는 것: 간선 그래프 캔버스, 드래그 편집, 레지스터 새로 만들기, 여러 사람의 검토 합치기.

## 6. 정확도 평가
### 6.1 골든 질문: 위키 표 `스펙 정답`
`질문 | 기대 사실 | 메모`. 기대 사실은 쉼표로 나눈 작은 문법:

```
reg:00600h              field:00600h[2:0]           val:00600h[2:0]=1
order:00100h<00101h<00102h<00202h        (답·절차에서 이 순서로 나와야 함)
pre:PSR_ENABLE<-PSR_CAPABLE              (선행 조건 간선)       rev:PSR2_ENABLE>=1.4
sec:§3.5.1.2            none:<글>        (스펙에 없음이 정답 — 답이 "명시 없음/확인 못 함"이어야 함)
```

### 6.2 채점기 두 층 (산문이 아니라 사실을 비교)
- **L1 추출 채점 (모델 0회, 수 초).** 기대 사실이 관계 표에 있는가: `reg/field/val` → `regs/fields/field_values`, `order` → `proc_steps` 의 순번,
  `pre` → `docs.deps` 닫힘, `rev` → `rev_min`. 보고: 사실 적중률, 빠진 사실 목록, 그 사실이 `confirmed` 인 비율.
  **재추출·결정 파일 변경 뒤 자동으로 돌고** 지난 실행과의 차이(새로 빠진 사실)를 동기화 결과에 한 줄로 보인다.
- **L2 답 채점 (질문당 모델 1회, 단추).** 질문을 평소 경로로 묻고, 답에서 §4.3의 정규식으로 사실을 뽑는다(주소, 비트 범위, `=값`, 번호 목록에서
  주소가 처음 나오는 순서, `(§…)` 표기). 지표:
  - **적중률** = 답에 나온 기대 사실 / 기대 사실. `order` 는 전부 맞아야 1.
  - **근거 없는 주장률** = 답의 사실 가운데 그 스펙의 표에 없는 것 / 답의 사실 전체. 목표 0.
  - **인용률** = `(§, 쪽)` 이 붙은 사실 문장 / 사실 문장. **`none` 정답률** = 없다고 답해야 할 문항에서 없다고 답한 비율.
- 결과는 `<project>/specs/releval.json` 에 20회분, 질문별 표(기대·답에서 뽑힌 것·차이). L2는 추출을 크게 바꾼 뒤와 릴리즈 전에 사람이 누른다.
- 채점기가 못 보는 것: 값은 맞는데 설명이 틀린 산문, 조건 갈래의 뜻. 그래서 L2 표에 답 원문을 같이 보여 사람이 훑을 수 있게 한다.

### 6.3 작은 확정 핵심으로 시작
네 주제 — **링크 트레이닝, 패널 전원 순서, 백라이트(PWM/AUX), PSR** — 의 절을 소유자가 탐색기에서 "핵심"으로 표시한다(절 제목 검색 → 별표).
검토 큐가 그 절의 항목부터 낸다. 주제당 질문 5개(레지스터 2, 순서 2, `none` 1)로 20문항. 이 20문항의 L1이 100%가 되는 것이 1단계의 끝이고,
그때 소유자는 탐색기의 절차 흐름과 `check_seq` 로 품질을 직접 본다. 나머지 스펙은 `proposed` 인 채로 쓰이며 답에 "(미확정)"이 붙는다.

## 7. 정직한 한계
- **실제 PDF 없이 약속할 수 없는 것**: DPCD 표의 실제 열 구성, 정의 칸 안 필드 표기, 병합 칸에서의 열 밀림, 절차가 번호 목록인지 산문인지.
  §3.1의 낱말 목록은 DP/eDP 문서의 일반적인 표기를 가정한 **출발점**이고, 회사 PC의 첫 실행(§9.2)이 `rel_issues` 수로 얼마나 빗나갔는지 보여 준다.
  규칙을 고치는 한 바퀴를 계획에 넣어야 한다.
- **그림에만 있는 정보**(전원 순서 타이밍 T1~T12, 링크 트레이닝 상태도)는 관계 표에 들어오지 않는다. 단계의 `timeout_text` 가 기호로 남고 답은
  "그림 x-y(N쪽)에 있다"가 된다. 앞 설계의 그림 설명(모델)을 켜도 그 수치는 근거로 쓰지 않는다 — 사람이 검토 화면에서 직접 넣은 값(`origin='person'`)만 쓴다.
- **문장 규칙은 놓친다(재현율).** 조건이 두 문장에 걸치거나 대명사로 가리키면 간선이 안 생긴다. 없는 간선은 "제약 없음"이 아니라 "모름"이다 —
  `REL_RULE` ⑦과 `check_seq` 요약 행이 이를 말하게 한다. 그래도 모델이 빈칸을 메울 수 있다. 답 뒤 점검은 주소·비트·값만 잡고 **틀린 인과 설명은 못 잡는다.**
- **패널의 실제 상태는 모른다.** 능력 레지스터 값은 패널마다 다르다. askdb는 스펙이 허용하는 것을 말할 뿐 그 패널에서 되는지는 말하지 못한다(`caps` 를 주면 그만큼만).
- **스펙끼리의 관계**: eDP는 DP 본문을 전제로 한다. DP 스펙 PDF가 같이 등록돼 있지 않으면 DP 쪽 레지스터·절차는 "이 창고에 없음"이다.
- **사용권·기밀**: VESA 규격은 회원 전용이다. 추출 결과(관계 표·결정 파일·캐시)는 모두 그 사람 PC의 프로젝트 폴더와 창고에만 있고, 좁힌 사본·공유에는
  소스 범위 규칙이 그대로 적용된다. 결정적 추출은 아무것도 내보내지 않는다. 모델 추출은 **절 글을 회사 모델 연결로 보낸다** — 문서마다 동의 창
  ("절 N개 · 약 X 토큰이 <연결 이름>으로 전송됩니다"), 동의는 문서별로 기억하고 언제든 끌 수 있으며, **"이 문서는 로컬만"** 을 켜면 모델 추출 단추가 사라진다.
  (채팅은 지금도 질문에 붙은 조각을 모델로 보낸다. 새로운 점은 한꺼번에 많이 보낸다는 것이다.) 보내도 되는지는 소유자와 회사 규정이 정한다.
- **비용(추정, 구현 때 실측)**: 500쪽 ≈ 본문 35만~50만 토큰. 고른 절만 보내면 절 150~300개 × (절 글 1,500 + 사전·규칙 1,200) ≈ 입력 40만~80만,
  출력 10만~20만, 검증 호출이 그 30% 안팎. 묶는 법: 핵심 절부터(§6.3), 문서당 기본 150절 한도, 시작 전 견적, 8절씩·멈춤·이어하기, 절 sha 캐시.
  1단계만 쓰면 0이다.

## 8. 구현 조각 (4개, 파일이 겹치지 않음)
공통 계약(조각 1이 만들고 2·3·4는 이 모양의 가짜로 병행):

```python
# askdb/specrel.py
RELX = 1
@dataclass
class Rel: regs: list[Reg]; fields: list[Field]; values: list[Value]; procs: list[Proc]; steps: list[Step]; edges: list[Edge]; issues: list[Issue]
def extract(parsed) -> Rel                                  # 순수, 모델 없음
def crosscheck(rel) -> list[Issue]
def apply_decisions(rel, decisions: dict, section_sha: dict) -> Rel
def store(con, source, path, rel) -> None                   # 7개 표에 쓰기
def decide(project, key, decision, edit=None) -> None       # relations.json 한 건
```

| 조각 | 내용 | 파일 | 모델 |
|---|---|---|---|
| **1. 결정적 추출·저장·매크로** | §2 표, §3.1 (a)~(d), §3.3 결정 파일·stale, §4.1 매크로(재귀 포함), 합성 스펙 확장 | `askdb/specrel.py`, `askdb/sql/specrel.sql`, `tests/specpdf_rel.py`, `tests/test_specrel.py` | 없음 |
| **2. 답·점검·채점** | 관계 카드, `REL_RULE`, 답 뒤 점검, `check_seq`, 위키 표 문법과 L1·L2 채점기 | `askdb/specanswer.py`, `askdb/sql/specseq.sql`, `askdb/specrel_eval.py`, `tests/test_spec_answer.py`, `tests/test_spec_seq.py`, `tests/test_specrel_eval.py` | L2만 |
| **3. 탐색기·검토 큐** | §5 전부, 절차 → diagram 소스 만들기 | `askdb/web_specrel.py`, `askdb/specflow.py`, `askdb/static/specrel.js`, `askdb/static/specrel.css`, `tests/test_web_specrel.py`, `tests/test_specflow.py` | 없음 |
| **4. 모델 추출** | §3.2 절 고르기·스키마·두 겹 검증·캐시·동의·견적·멈춤 | `askdb/specrel_ai.py`, `askdb/web_specrel_ai.py`, `askdb/static/specrel_ai.js`, `tests/test_specrel_ai.py` | 있음 |

- 지휘자가 병합 때 넣는 줄(공유 파일): `ingest` 의 스펙 저장 뒤 `specrel.store(...)` 호출, `scoped._strip` 의 표 목록, `model` 의 SQL 파일 목록 2개,
  `agent.find_snippets` 의 카드 붙이기 한 줄과 `REL_RULE`, `web.py` 경로 등록, 자료 목록의 "탐색기" 링크.
- 순서: **1 → (2, 3 동시) → 4.** 조각 4는 소유자가 1~3을 실제 스펙에서 본 뒤에 시작 여부를 정한다(안 해도 1~3은 완결된다).
- **가장 먼저 만들 것: 조각 1.** 레지스터·필드 표와 `docs.reg`/`docs.deps`/`docs.proc` 만으로 "주소·비트·값·순서를 원문 표에서 그대로"가 되고,
  비용·전송·동의 문제가 하나도 없으며, 나머지 세 조각이 모두 이 표 위에 선다.

## 9. 수용 시험
### 9.1 합성 스펙으로 (실제 PDF 없이)
`tests/specpdf_rel.py` 가 앞 설계의 `tests/specpdf.py` 생성기를 불러 관계가 든 스펙을 만든다(앞 설계 파일은 고치지 않는다):
능력 레지스터 `00070h`(비트 0 `FOO_CAP`, 비트 7:1 예약), 제어 `00170h`(비트 0 `FOO_ENABLE` — 설명 "valid only when FOO_CAP = 1",
비트 1 `BAR_ENABLE` — "eDP v1.4 or higher", "shall not be set simultaneously with FOO_ENABLE", 비트 3:2 `FOO_MODE` 값 `00b/01b` + `Reserved`),
상태 `02070h`(비트 0 `FOO_ACTIVE` RO — "indicates the status of FOO_ENABLE", 비트 1 W1C), 정의 칸 안 필드 표기 변형 하나, 범위 행,
8단계 절차 "FOO Entry"(read cap → `If FOO_CAP = 1,` write enable → wait 200 us → poll `FOO_ACTIVE` until 1 within 10 ms → otherwise …),
"after completing Link Training (Section 3.5.1.2)" 문장, 이름이 셋인 모호한 문장 하나, 표에 없는 이름을 쓰는 단계 하나, 시간이 `T3` 인 단계 하나.

| # | 시험 | 통과 조건 |
|---|---|---|
| R1 | 레지스터·필드 | 주소·이름·비트 범위·권한(RO/RW/W1C)·예약·값 뜻이 정답과 일치. 두 표기 꼴 모두. 머리 행 낱말이 다른 변형에서도 |
| R2 | 절차 | 8단계의 순번·label·actor·action·대상 키·값·`timeout_us`(200, 10000)·`cond`·`on_fail`. `T3` 단계는 `timeout_text` 만 |
| R3 | 간선 | `gated_by`, `requires_rev(1.4)`, `mutually_exclusive`, `status_of`, 절차 `follows` 가 각각 1개씩 맞는 방향으로. 모든 quote가 절 글의 부분 문자열 |
| R4 | 모르면 안 만든다 | 모호한 문장·표에 없는 이름에서 간선 0개, `rel_issues` 에 `ambiguous`·`unresolved` 각 1행 |
| R5 | 교차 점검 | 일부러 넣은 겹치는 비트·RO 쓰기 단계·폭 넘는 값이 각각 걸림 |
| R6 | 닫힘 | `docs.deps('BAR_ENABLE')` 가 개정 조건과 배타 상대를 돌려줌. 순환을 심은 변형에서 끝나고 `truncated` 없이 각 키 1회 |
| R7 | 절차 사슬 | `docs.proc_chain('FOO Entry')` 가 Link Training 을 앞에, `FOO_CAP` 선행 조건을 포함 |
| R8 | 결정 | 확정 → 재빌드 뒤에도 `confirmed`. 절 글을 바꾼 변형 → `stale`. 버림 → 어떤 매크로에도 안 나옴. 고침 → `origin='person'` |
| R9 | 증분·범위 | 두 번째 동기화에서 `extract` 0회. 좁힌 사본에 다른 소스의 관계 행 0 |
| R10 | 카드·규칙 | 질문에 `0x170` 이 있으면 카드가 조각 앞에, 깊이 1 간선과 "더 깊은 조건 N개" 줄 포함, 4,000자 안. 카드 없는 질문의 프롬프트는 지금과 같음 |
| R11 | 답 뒤 점검 | 가짜 답의 없는 주소·없는 비트 범위·예약 값이 각각 표시되고, 맞는 값은 표시 없음 |
| R12 | 시퀀스 점검 | 올바른 순서 → 위반 0 + 요약 행. 뒤집은 순서·예약 비트·RO 쓰기·폴링 빠짐·짧은 대기·둘 다 켬·`rev=1.3` 이 각각 그 등급으로. `caps` 유무에 따라 위반/조건 |
| R13 | 채점 | L1: 4문항(하나는 틀린 기대) → 3/4 와 빠진 사실. L2(가짜 모델 답): 적중률·근거 없는 주장률·`none` 정답이 손계산과 일치. 재추출 뒤 차이 보고 |
| R14 | 흐름 그림 | 8단계 절차의 diagram 소스가 `diagram` 으로 그려지고 조건 가지 2개, 마디마다 쪽 번호. 70단계 변형은 접혀서 한도 안 |
| R15 | 검토 큐 | 순서(점검 걸림 → 핵심 → 모델 → 나머지), 확정·고침·버림이 결정 파일에 기록, "표 전체 확정"이 간선을 건드리지 않음 |
| R16 | 모델 추출 | 가짜 모델로: 동의 전 호출 0, 로컬만이면 단추 없음, 사전에 없는 키·절에 없는 quote 는 버림, 검증 `아니오` 는 버림, 같은 절 두 번째는 캐시, 한도 초과분 안 보냄 |

### 9.2 회사 PC에서 10분 확인 (실제 eDP 1.5 PDF, 조각 1~3 뒤, 모델 추출 없이)
1. (1분) 동기화 뒤 자료 목록의 숫자: "레지스터 N · 필드 N · 절차 N · 간선 N · 점검 걸림 N". 레지스터가 0이거나 점검 걸림이 레지스터 수의 절반을 넘으면
   거기서 멈추고 숫자와 표 한 쪽의 생김새(열 머리 글)를 알려 준다 — 규칙을 고쳐야 한다는 뜻이다.
2. (2분) 탐색기에서 잘 아는 레지스터 셋(예: `00600h`, 백라이트 제어, PSR 설정)을 연다. 비트 띠·값 뜻·권한을 PDF 그 쪽과 나란히 본다.
3. (2분) 절차 탭에서 링크 트레이닝 또는 PSR 진입을 연다. 단계 순서·조건 가지·빠진 단계를 PDF와 비교한다.
4. (2분) 검토 큐에서 핵심 절의 항목 10개를 넘겨 본다. 맞는 것/틀린 것 수를 센다(이 비율이 규칙의 정밀도다).
5. (2분) 평소 쓰는 초기화 시퀀스 하나를 시퀀스 점검에 붙여 넣는다. 걸린 항목이 실제로 스펙 문장과 맞는가.
6. (1분) 평소 틀리던 질문 하나를 채팅에 묻는다. 답이 선행 조건 → 단계 → 확인 순서인가, 주소·비트에 §·쪽이 붙었는가, "(미확정)"·"스펙에 명시 없음"이 보이는가.

알려 줄 것: 1번의 숫자 다섯 개, 4번의 맞음/틀림 수, 5번에서 틀리게 걸렸거나 놓친 것. 이 세 가지로 다음 한 바퀴(규칙 고치기 또는 조각 4 시작)를 정한다.
