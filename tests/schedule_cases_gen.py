"""Writes tests/schedule_cases.json, the cases both askdb/schedule.py and static/schedule.js must pass
(design-boards.md 10). Run: `python tests/schedule_cases_gen.py`.

The `edit` outputs are written by hand here and checked against the implementation while generating (the
generator stops on a difference); `parse`, `read` and `geometry` come from the implementation and were read
through once by hand. A case is added here, never as a private rule on one side.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb import schedule as S  # noqa: E402

DESIGN = """제목: 3월 출시 준비
## 할 일
- 로그인 화면 시안 [[디자인/로그인 화면]] @김민수 #디자인 2026-03-20 !높음
  - [x] 색 대비 확인
  - [ ] 아이콘 정리
  메모: 시안 2안으로 진행
- 결제 오류 수정 @이서연 #버그 2026-03-10~2026-03-14 40% ^pay
## 진행 중
- 베타 시험 2026-03-15~2026-03-25 <^pay
## 완료
- ◆ 출시 2026-03-31"""

TIMELINE = """제목: 3월 출시 일정
단위: 주
## 1단계
- 설계 2026-03-02~2026-03-13 ^design
- 구현 2026-03-09~2026-03-27 60% ^build <^design
## 2단계
- ◆ 출시 2026-03-31
- 문서 정리
## 메모
- 날짜 없는 일"""

K = "## 할 일\n- A\n- B\n## 진행 중\n- C\n## 완료\n- D"

PARSE = [
    ("empty", "kanban", ""),
    ("only a newline", "kanban", "\n"),
    ("only blanks", "kanban", "  \n\t\n"),
    ("design example", "kanban", DESIGN),
    ("timeline example", "timeline", TIMELINE),
    ("design example CRLF", "kanban", DESIGN.replace("\n", "\r\n")),
    ("design example trailing newline", "kanban", DESIGN + "\n"),
    ("tabs", "kanban", "## a\n\t- x\n- y\t@k\t2026-03-01"),
    ("unicode and emoji", "kanban", "## 🙂 열\n- 제목 😀 @이름 #라벨 2026-03-01"),
    ("combining hangul", "kanban", "## ᄀ\n- \u1100\u1161\u11a8 @\u1100\u1161"),
    ("meta english keys", "kanban", "title: T\nview: timeline\nzoom: week\ndone: 끝\n## a\n- x"),
    ("meta repeated key", "kanban", "제목: 가\n제목: 나\n## a"),
    ("meta after an item is unknown", "kanban", "- x\n제목: T"),
    ("meta invalid values", "kanban", "보기: 엉뚱\n단위: 년\n제목:\n완료:\n## a"),
    ("meta colon in value", "kanban", "제목:   시간: 10:30  \n## a"),
    ("meta full-width colon is unknown", "kanban", "제목： T\n## a"),
    ("meta between unknown lines", "kanban", "안내 글\n제목: T\n## a"),
    ("section forms", "kanban", "# 하나\n## 둘\n### 셋\n[넷]\n#### 다섯\n## \n#없음"),
    ("section names", "kanban", "##   공백 이름   \n## a  b\n[ 대괄호 ]"),
    ("bracket section not a link", "kanban", "[[노트]]\n[x]\n[ ]\n[a]"),
    ("items before the first section", "kanban", "- u1\n- u2\n## a\n- x"),
    ("boxes", "kanban", "## a\n- [ ] 가\n- [x] 나\n- [X] 다\n- [x]\n- [ ]\n- [x]붙임\n- [y] 라"),
    ("milestones", "timeline", "## a\n- ◆ 가 2026-03-01\n- <> 나 2026-03-02\n- ◆\n- ◆가\n- [x] ◆ 다"),
    ("all tokens", "kanban", "## a\n- 제목 [[노트|글]] @a #b 2026-03-10~2026-03-14 !높음 40% ^id1 <^id0"),
    ("tokens in any order", "kanban", "## a\n- 제목 ^i 40% !낮음 #b @a 2026-03-10 [[n]]"),
    ("token-like words in the title", "kanban", "## a\n- #3 이슈 정리 #버그\n- 2026-03-01 보고 @k"),
    ("escaped token-like words", "kanban", "## a\n- 정리 \\#1 \\2026-03-01\n- \\@k 님 \\!높음\n- \\^x"),
    ("title is only escaped words", "kanban", "## a\n- \\#1\n- \\#1 \\#2"),
    ("invalid dates stay title", "kanban", "## a\n- a 2026-02-30\n- b 2026-13-01\n- c 2023-02-29\n- d 2026-3-5"),
    ("leap day", "kanban", "## a\n- a 2024-02-29\n- b 2100-02-29\n- c 2000-02-29"),
    ("year bounds", "kanban", "## a\n- a 1899-12-31\n- b 1900-01-01\n- c 2199-12-31\n- d 2200-01-01"),
    ("range end before start", "timeline", "## a\n- a 2026-03-14~2026-03-10\n- b 2026-03-10~2026-03-10"),
    ("range with one bad half", "kanban", "## a\n- a 2026-03-10~2026-02-30\n- b 2026-03-10~\n- c ~2026-03-10"),
    ("range with spaces is two words", "kanban", "## a\n- a 2026-03-10 ~ 2026-03-14"),
    ("repeated single tokens", "kanban", "## a\n- a 2026-03-01 2026-03-05 !낮음 !높음 10% 20% ^a ^b"),
    ("repeated range and date", "kanban", "## a\n- a 2026-03-01~2026-03-05 2026-03-09"),
    ("repeated links", "kanban", "## a\n- a [[첫째]] [[둘째]] @k"),
    ("link forms", "kanban", "## a\n- a [[a b]] @k\n- b [[열림 @k\n- c [[]]\n- d [[ x ]]\n- e [[a]]b"),
    ("priority aliases", "kanban", "## a\n- a !높음\n- b !보통\n- c !낮음\n- d !high\n- e !MID\n- f !low\n- g !긴급\n- h !없음"),
    ("progress bounds", "kanban", "## a\n- a 0%\n- b 100%\n- c 101%\n- d 007%\n- e 1000%\n- f 40 %\n- g %"),
    ("ids", "kanban", "## a\n- a ^ok-id_1\n- b ^가나다\n- c ^abcdefghijklmnopqrstuvwxy\n- d ^a.b\n- e ^"),
    ("after ids", "kanban", "## a\n- a <^x <^y\n- b <^\n- c <^a.b\n- d <^x @k"),
    ("name length", "kanban", "## a\n- a @" + "n" * 40 + "\n- b @" + "n" * 41 + "\n- c @"),
    ("label length", "kanban", "## a\n- a #" + "l" * 30 + "\n- b #" + "l" * 31 + "\n- c #"),
    ("duplicate names", "kanban", "## a\n- a @k @k #l #l"),
    ("sub-lines", "kanban", "## a\n- x\n  - [x] 가\n  * [ ] 나\n  메모: 글\n  메모:\n  [[노트]]\n    깊은 줄\n  그냥 글\n- y"),
    ("sub-line after a blank is not a sub-line", "kanban", "## a\n- x\n\n  - [ ] 가\n  메모: 나"),
    ("one space is not a sub-line", "kanban", "## a\n- x\n - [ ] 가\n - y"),
    ("sub-line link when the item has one", "kanban", "## a\n- x [[a]]\n  [[b]]"),
    ("sub-line link alone", "kanban", "## a\n- x\n  [[ 노트 ]]"),
    ("indented items", "kanban", "## a\n   - three\n    - four\n\t- tab\n- top"),
    ("indented sections", "kanban", "  ## a\n   ## b\n    ## c"),
    ("sub-line of an indented item", "kanban", "## a\n   - x\n     - [ ] 가\n    그냥\n  덜 들여씀"),
    ("long line is unknown", "kanban", "## a\n- x\n  " + "y" * 2100 + "\n" + "z" * 2100 + "\n- " + "w" * 1990),
    ("check rows over the limit", "kanban", "## a\n- x\n" + "".join(f"  - [ ] c{n}\n" for n in range(22))),
    ("unknown lines", "kanban", "안내\n## a\n- x\n```\n| a | b |\n전혀 다른 글\n- y"),
    ("empty item", "kanban", "## a\n- \n-\n---\n- - \n* "),
    ("star bullets", "kanban", "## a\n* x @k\n* [x] y"),
    ("title with many spaces", "kanban", "## a\n- a   b \t c    @k  2026-03-01   "),
    ("words that are not tokens", "kanban", "## a\n- @ # ! ^ <^ % ~\n- a @ b"),
    ("only tokens", "kanban", "## a\n- @a #b 2026-03-01\n- ◆ 2026-03-02"),
    ("percent with space", "kanban", "## a\n- a 40 %"),
    ("a lone carriage return inside", "kanban", "## a\n- x\ry @k\n- z"),
    ("body ending with a carriage return", "kanban", "## a\n- x\r"),
    ("mixed line ends", "kanban", "## a\r\n- x\n- y\r\n"),
    ("blank lines around", "kanban", "\n\n## a\n\n- x\n\n\n- y\n\n"),
    ("done section by default name", "kanban", "## 할 일\n- a\n## Done\n- b"),
    ("done section 끝", "kanban", "## 끝\n- a"),
    ("done section by meta", "kanban", "완료: 배포\n## 할 일\n- a\n## 배포\n- b\n## 완료\n- c"),
    ("done meta names nothing", "kanban", "완료: 없는 열\n## 완료\n- c"),
    ("done meta case", "kanban", "done: DONE\n## done\n- c\n## Done\n- d"),
    ("timeline sections", "timeline", "## 묶음 1\n- a 2026-03-01~2026-03-05\n## 묶음 2\n- b 2026-03-04"),
    ("tasks form", "kanban", "- [ ] 가\n- [x] 나 @k 2026-03-01\n  메모: 글\n- [ ] 다"),
    ("tasks form unchecked only", "kanban", "- [ ] 가\n- [ ] 나"),
    ("tasks form with a sub checklist", "kanban", "- [ ] 가\n  - [x] 나\n  - [ ] 다"),
    ("tasks form with a stray line is native", "kanban", "- [ ] 가\n안내\n- [x] 나"),
    ("tasks form with a plain item is native", "kanban", "- [ ] 가\n- 나"),
    ("tasks form with a section is native", "kanban", "## a\n- [ ] 가\n- [x] 나"),
    ("tasks form with meta is native", "kanban", "제목: T\n- [ ] 가"),
    ("tasks form with an unknown sub line", "kanban", "- [ ] 가\n  그냥 글\n- [x] 나"),
    ("table form", "kanban", "| 제목 | 상태 | 담당 |\n|---|---|---|\n| 가 | 할 일 | 김 |\n| 나 | 완료 | |"),
    ("table form all columns", "kanban",
     "| 이름 | 열 | 담당자 | 태그 | 시작 | 종료 | 우선순위 | 진행 | 메모 |\n| :-- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
     "| 가 | 진행 중 | 김, 이 | a b | 2026-03-01 | 2026-03-05 | 높음 | 40% | 글 |\n| 나 | | @박 | #c | 2026-03-09 | | high | 100 | |"),
    ("table form timeline", "timeline",
     "| 작업 | 묶음 | 시작일 | 마감일 |\n|---|---|---|---|\n| 가 | 1단계 | 2026-03-01 | 2026-03-05 |\n| 나 | 2단계 | 2026-03-06 | 2026-03-09 |"),
    ("table form no title head", "kanban", "| 상태 | 가 |\n|---|---|\n| 할 일 | 첫째 |"),
    ("table form escaped pipe", "kanban", "| 제목 | 담당 |\n|---|---|\n| a \\| b | k |"),
    ("table form with text after", "kanban", "| 제목 |\n|---|\n| 가 |\n\n안내 글\n- [ ] 나"),
    ("table form bad cells become notes", "kanban",
     "| 제목 | 시작 | 우선순위 | 진행 |\n|---|---|---|---|\n| 가 | 내일 | 급함 | 많이 |"),
    ("table form without outer pipes", "kanban", "제목 | 담당\n--- | ---\n가 | 나"),
    ("a table is not a table without a rule", "kanban", "| 제목 | 담당 |\n| 가 | 나 |"),
    ("a table with sections is native", "kanban", "## a\n| 제목 |\n|---|\n| 가 |"),
    ("table with different column counts", "kanban", "| a | b |\n|---|\n| 1 | 2 |"),
    ("json looking text", "kanban", '{"columns": []}'),
    ("many items", "kanban", "## a\n" + "".join(f"- 항목 {n} @k\n" for n in range(40))),
]

# lenient reading (`read`): the model of the body after the lenient rules
READ = [
    ("valid body", "kanban", DESIGN),
    ("json columns", "kanban", '{"title": "T", "columns": [{"name": "할 일", "cards": [{"title": "가", "assignee": "김", '
                               '"due": "2026/03/20", "tags": ["a", "b"], "priority": "high", "progress": 40}, "나"]}, '
                               '{"name": "완료", "cards": [{"name": "다", "start": "2026-03-01", "end": "2026-03-05"}]}]}'),
    ("json list of items", "timeline", '[{"title": "가", "status": "1단계", "start": "2026.03.01", "end": "2026.03.05"}, '
                                       '{"title": "나", "status": "2단계", "due": "2026년 3월 9일", "owner": ["김", "이"]}]'),
    ("json items key", "kanban", '{"items": [{"title": "가", "column": "A"}, {"title": "나", "column": "B"}]}'),
    ("json without items stays text", "kanban", '{"a": 1}'),
    ("broken json stays text", "kanban", '{"columns": ['),
    ("slash dates", "kanban", "## a\n- 가 2026/3/5\n- 나 2026/03/20"),
    ("dot dates", "kanban", "## a\n- 가 2026.03.05 @k"),
    ("dash dates without zeros", "kanban", "## a\n- 가 2026-3-5"),
    ("korean dates", "kanban", "## a\n- 가 2026년 3월 5일 !높음"),
    ("korean date without a year is title", "kanban", "## a\n- 가 3월 5일"),
    ("spaced range", "timeline", "## a\n- 가 2026-03-10 - 2026-03-14\n- 나 2026-03-10 → 2026-03-14\n- 다 2026-03-10 ~ 2026-03-14"),
    ("spaced range with loose dates", "timeline", "## a\n- 가 2026.03.10 ~ 2026.03.14 40%"),
    ("owner in parentheses", "kanban", "## a\n- 가 (담당: 홍길동) 2026-03-05\n- 나 (담당자:김)"),
    ("full-width colon in meta", "kanban", "제목： 가\n보기：표\n## a\n- x"),
    ("full-width colon after the items is text", "kanban", "## a\n- x\n제목： 가"),
    ("loose date in the middle of the title", "kanban", "## a\n- 2026.03.05 보고서 작성"),
    ("loose date before a word that is not a token", "kanban", "## a\n- 가 2026.03.05 완료됨"),
    ("task list stays foreign", "kanban", "- [ ] 가 2026/3/5\n- [x] 나"),
    ("table stays foreign", "kanban", "| 제목 | 마감 |\n|---|---|\n| 가 | 2026-03-05 |"),
    ("mixed fixes", "timeline", "제목： 일정\n## 1단계\n- 가 (담당: 김) 2026.03.01 → 2026.03.05\n- 나 2026/3/9"),
    ("invalid loose date", "kanban", "## a\n- 가 2026.02.30"),
]

CANONICAL = [
    ("empty", "kanban", "", ""),
    ("design example is canonical", "kanban", DESIGN, DESIGN),
    ("timeline example is canonical", "timeline", TIMELINE, TIMELINE),
    ("messy spacing and aliases", "kanban",
     "title:  x \nview: board\n# 열\n*   [X]  ◆  항목   @a   @b   #l 2026-03-10  !high  040%  ^i  <^j\n   메모:  글  \n  - [x]   체크  ",
     "제목: x\n보기: 보드\n## 열\n- [x] ◆ 항목 @a @b #l 2026-03-10 !높음 40% ^i <^j\n  메모: 글\n  - [x] 체크"),
    ("unnamed items come first", "kanban", "- u\n## a\n- x", "- u\n## a\n- x"),
    ("blank lines are dropped", "kanban", "\n## a\n\n- x\n\n- y\n", "## a\n- x\n- y"),
    ("unknown lines go to the end", "kanban", "안내\n## a\n- x\n끝\n- y", "## a\n- x\n- y\n안내\n끝"),
    ("unknown sub lines stay with their item", "kanban", "## a\n- x\n  그냥 글\n- y", "## a\n- x\n  그냥 글\n- y"),
    ("tasks form", "kanban", "- [ ] 가\n- [x] 나 @k", "## 할 일\n- [ ] 가\n## 완료\n- [x] 나 @k"),
    ("table form", "kanban", "| 제목 | 상태 | 담당 | 마감 |\n|---|---|---|---|\n| 가 | 할 일 | 김 | 2026-03-05 |\n| 나 | 완료 | | |",
     "## 할 일\n- 가 @김 2026-03-05\n## 완료\n- 나"),
    ("table form notes and unknown lines", "kanban", "| 제목 | 비고 |\n|---|---|\n| 가 | 글 |\n\n안내",
     "- 가\n  메모: 비고: 글\n안내"),
    ("token-like title words are escaped", "kanban", "## a\n- \\#1 이슈 \\#2", "## a\n- #1 이슈 \\#2".replace("- #1", "- #1")),
    ("title that is a date", "kanban", "## a\n- \\2026-03-01", "## a\n- \\2026-03-01"),
    ("repeats are dropped", "kanban", "## a\n- a 2026-03-01 2026-03-05 !낮음 !높음", "## a\n- a 2026-03-05 !높음"),
    ("range kept as written", "timeline", "## a\n- a 2026-03-14~2026-03-10", "## a\n- a 2026-03-14~2026-03-10"),
    ("link alone on a line", "kanban", "## a\n- x\n  [[노트]]", "## a\n- x [[노트]]"),
    ("empty sections are kept", "kanban", "## a\n## b\n- x\n## c", "## a\n## b\n- x\n## c"),
    ("meta order", "kanban", "완료: 끝\n단위: 월\n보기: 표\n제목: T\n## a", "제목: T\n보기: 표\n단위: 월\n완료: 끝\n## a"),
    ("tokens in canonical order", "kanban", "## a\n- x ^i 40% !낮음 #b @a 2026-03-10 [[n]]",
     "## a\n- x [[n]] @a #b 2026-03-10 !낮음 40% ^i"),
]

# (name, lang, body, op, out)
EDITS: list = []


def E(name, body, op, out, lang="kanban"):
    EDITS.append((name, lang, body, op, out))


def op(kind, **kw):
    return {"kind": kind, **kw}


# move
E("move to another section end", K, op("move", item=0, section=1), "## 할 일\n- B\n## 진행 중\n- C\n- A\n## 완료\n- D")
E("move before an item", K, op("move", item=0, section=1, before=2), "## 할 일\n- B\n## 진행 중\n- A\n- C\n## 완료\n- D")
E("move up inside a section", K, op("move", item=1, section=0, before=0), "## 할 일\n- B\n- A\n## 진행 중\n- C\n## 완료\n- D")
E("move down to the end of its section", K, op("move", item=0, section=0), "## 할 일\n- B\n- A\n## 진행 중\n- C\n## 완료\n- D")
E("move into the last section (the body has no final newline)", K, op("move", item=2, section=2),
  "## 할 일\n- A\n- B\n## 진행 중\n## 완료\n- D\n- C")
E("move out of the last section", K, op("move", item=3, section=0), "## 할 일\n- A\n- B\n- D\n## 진행 중\n- C\n## 완료")
E("move into an empty section", "## a\n- x\n## b\n## c", op("move", item=0, section=1), "## a\n## b\n- x\n## c")
E("move into an empty last section", "## a\n- x\n## b", op("move", item=0, section=1), "## a\n## b\n- x")
E("move takes its sub lines", "## a\n- x\n  - [ ] c1\n  메모: m\n- y\n## b", op("move", item=0, section=1),
  "## a\n- y\n## b\n- x\n  - [ ] c1\n  메모: m")
E("move across an unknown line", "## a\n- x\nstray\n- y\n## b\n- z", op("move", item=0, section=0),
  "## a\nstray\n- y\n- x\n## b\n- z")
E("move that changes nothing", K, op("move", item=0, section=0, before=1), None)
E("move before itself", K, op("move", item=1, section=0, before=1), None)
E("move into the unnamed section", "- u\n## a\n- x", op("move", item=1, section=-1), "- u\n- x\n## a")
E("move into an empty unnamed section after the meta", "제목: t\n## a\n- x", op("move", item=0, section=-1), "제목: t\n- x\n## a")
E("move CRLF", "## a\r\n- x\r\n## b\r\n- y", op("move", item=0, section=1), "## a\r\n## b\r\n- y\r\n- x")
E("move keeps a trailing newline", "## a\n- x\n## b\n- y\n", op("move", item=0, section=1), "## a\n## b\n- y\n- x\n")
E("move to a section that does not exist", K, op("move", item=0, section=9), None)
E("move a missing item", K, op("move", item=9, section=0), None)
E("move does not touch a done box", "## a\n- [ ] x\n## 완료", op("move", item=0, section=1), "## a\n## 완료\n- [ ] x")
# dates
E("date changes", "## a\n- A @kim 2026-03-20", op("dates", item=0, start=None, end="2026-03-21"), "## a\n- A @kim 2026-03-21")
E("range resizes", "## a\n- B 2026-03-10~2026-03-14 40%", op("dates", item=0, start="2026-03-10", end="2026-03-16"),
  "## a\n- B 2026-03-10~2026-03-16 40%")
E("single date becomes a range", "- A 2026-03-20", op("dates", item=0, start="2026-03-18", end="2026-03-20"), "- A 2026-03-18~2026-03-20")
E("range becomes a single date", "- B 2026-03-10~2026-03-14", op("dates", item=0, start=None, end="2026-03-14"), "- B 2026-03-14")
E("a date is appended after the last token", "- A @kim", op("dates", item=0, start="2026-03-01", end="2026-03-05"),
  "- A @kim 2026-03-01~2026-03-05")
E("a single date is appended before trailing spaces", "- A  ", op("dates", item=0, start=None, end="2026-03-01"), "- A 2026-03-01  ")
E("the date goes with its space", "- A @kim 2026-03-20", op("dates", item=0, start=None, end=None), "- A @kim")
E("the date of the first token", "- 2026-03-20", op("dates", item=0, start=None, end=None), "- ")
E("leap day", "- A 2024-02-28", op("dates", item=0, start=None, end="2024-02-29"), "- A 2024-02-29")
E("an impossible date", "- A 2026-03-01", op("dates", item=0, start=None, end="2026-02-30"), None)
E("a start without an end is a single date", "- A", op("dates", item=0, start="2026-03-01", end=None), "- A 2026-03-01")
E("a milestone date", "- ◆ M 2026-03-31", op("dates", item=0, start=None, end="2026-04-02"), "- ◆ M 2026-04-02", "timeline")
E("the date nearest the end is the one that changes", "- A 2026-03-01 2026-03-05",
  op("dates", item=0, start=None, end="2026-03-09"), "- A 2026-03-01 2026-03-09")
E("dates on a CRLF body", "## a\r\n- A\r\n", op("dates", item=0, start=None, end="2026-03-01"), "## a\r\n- A 2026-03-01\r\n")
E("same dates", "- A 2026-03-01", op("dates", item=0, start=None, end="2026-03-01"), None)
# set
E("title", "- A @kim 2026-03-20", op("set", item=0, field="title", value="Alpha 2"), "- Alpha 2 @kim 2026-03-20")
E("title of an item with no title", "- @kim", op("set", item=0, field="title", value="X"), "- X @kim")
E("title that ends in a token-like word", "- A", op("set", item=0, field="title", value="이슈 #3"), "- 이슈 \\#3")
E("title made empty", "- A @kim", op("set", item=0, field="title", value=""), "- @kim")
E("title with a line break", "- A", op("set", item=0, field="title", value="가\n나"), "- 가 나")
E("title keeps the box and the milestone", "## a\n- [x] ◆ A @k", op("set", item=0, field="title", value="B"), "## a\n- [x] ◆ B @k")
E("same title", "- A @k", op("set", item=0, field="title", value="A"), None)
E("assignee added", "- A @kim", op("set", item=0, field="assignees", value=["kim", "lee"]), "- A @kim @lee")
E("assignee replaced", "- A @kim #x", op("set", item=0, field="assignees", value=["lee"]), "- A @lee #x")
E("assignees removed", "- A @kim #x", op("set", item=0, field="assignees", value=[]), "- A #x")
E("assignee with a space", "- A", op("set", item=0, field="assignees", value=["김 민수"]), "- A @김_민수")
E("assignees removed from the first token", "- @kim @lee", op("set", item=0, field="assignees", value=["lee"]), "- @lee")
E("last token removed from an item", "- @kim", op("set", item=0, field="assignees", value=[]), "- ")
E("label added to a bare item", "- A", op("set", item=0, field="labels", value=["bug"]), "- A #bug")
E("priority added", "- A 2026-03-20", op("set", item=0, field="priority", value="high"), "- A 2026-03-20 !높음")
E("priority alias replaced", "- A !high", op("set", item=0, field="priority", value="low"), "- A !낮음")
E("priority removed", "- A !높음 @k", op("set", item=0, field="priority", value=None), "- A @k")
E("priority invalid", "- A", op("set", item=0, field="priority", value="urgent"), None)
E("progress changed", "- A 40%", op("set", item=0, field="progress", value=50), "- A 50%")
E("progress added", "- A", op("set", item=0, field="progress", value=0), "- A 0%")
E("progress out of range", "- A", op("set", item=0, field="progress", value=101), None)
E("id set", "- A", op("set", item=0, field="id", value="a1"), "- A ^a1")
E("id invalid", "- A", op("set", item=0, field="id", value="a b"), None)
E("after set", "- B", op("set", item=0, field="after", value=["a1", "a2"]), "- B <^a1 <^a2")
E("after changed", "- B <^a1", op("set", item=0, field="after", value=["a3"]), "- B <^a3")
E("link added", "- A", op("set", item=0, field="link", value="노트"), "- A [[노트]]")
E("link removed", "- A [[노트]] @k", op("set", item=0, field="link", value=None), "- A @k")
E("link replaced", "- A [[노트]] @k", op("set", item=0, field="link", value="다른 노트|글"), "- A [[다른 노트|글]] @k")
E("link from a sub line is replaced", "- A\n  [[노트]]", op("set", item=0, field="link", value="새"), "- A\n  [[새]]")
E("link from a sub line is removed", "- A\n  [[노트]]\n- B", op("set", item=0, field="link", value=None), "- A\n- B")
E("box ticked", "- [ ] A", op("set", item=0, field="checked", value=True), "- [x] A")
E("box unticked", "## a\n- [x] A", op("set", item=0, field="checked", value=False), "## a\n- [ ] A")
E("box added", "## a\n- A", op("set", item=0, field="checked", value=True), "## a\n- [x] A")
E("box removed", "## a\n- [x] A @k", op("set", item=0, field="checked", value=None), "## a\n- A @k")
E("milestone added", "- A 2026-03-31", op("set", item=0, field="milestone", value=True), "- ◆ A 2026-03-31")
E("milestone after the box", "## a\n- [ ] A", op("set", item=0, field="milestone", value=True), "## a\n- [ ] ◆ A")
E("milestone removed", "- ◆ A", op("set", item=0, field="milestone", value=False), "- A")
E("milestone alias removed", "- <> A", op("set", item=0, field="milestone", value=False), "- A")
E("unknown field", "- A", op("set", item=0, field="color", value="red"), None)
# checklist and note
E("check ticked", "- A\n  - [ ] c1\n  - [x] c2", op("check", item=0, row=0), "- A\n  - [x] c1\n  - [x] c2")
E("check unticked", "- A\n  - [ ] c1\n  - [x] c2", op("check", item=0, row=1), "- A\n  - [ ] c1\n  - [ ] c2")
E("check row that does not exist", "- A\n  - [ ] c1", op("check", item=0, row=3), None)
E("check row added", "- A\n  - [ ] c1\n- B", op("checkAdd", item=0, text="c2"), "- A\n  - [ ] c1\n  - [ ] c2\n- B")
E("check row added at the end of the body", "- A", op("checkAdd", item=0, text="c"), "- A\n  - [ ] c")
E("check row added to an indented item", "## a\n   - A\n- B", op("checkAdd", item=0, text="c"), "## a\n   - A\n     - [ ] c\n- B")
E("empty check row", "- A", op("checkAdd", item=0, text=" "), None)
E("check row removed", "- A\n  - [ ] c1\n  - [ ] c2", op("checkDel", item=0, row=0), "- A\n  - [ ] c2")
E("last check row removed", "- A\n  - [ ] c1\n- B", op("checkDel", item=0, row=0), "- A\n- B")
E("check text", "- A\n  - [ ] c1", op("checkText", item=0, row=0, text="새 글"), "- A\n  - [ ] 새 글")
E("check text of an empty row", "- A\n  - [ ]", op("checkText", item=0, row=0, text="글"), "- A\n  - [ ] 글")
E("note added", "- A\n- B", op("note", item=0, text="메모 글"), "- A\n  메모: 메모 글\n- B")
E("note changed", "- A\n  메모: 옛\n- B", op("note", item=0, text="새"), "- A\n  메모: 새\n- B")
E("note removed", "- A\n  메모: 옛\n- B", op("note", item=0, text=""), "- A\n- B")
# add and remove
E("add to a section", "## a\n- x\n## b", op("add", section=0, fields={"title": "n", "assignees": ["k"], "end": "2026-03-01"}),
  "## a\n- x\n- n @k 2026-03-01\n## b")
E("add to an empty section", "## a\n## b", op("add", section=1, fields={"title": "n"}), "## a\n## b\n- n")
E("add after the last line of the body", "## a\n- x", op("add", section=0, fields={"title": "n"}), "## a\n- x\n- n")
E("add keeps the trailing newline", "## a\n- x\n", op("add", section=0, fields={"title": "n"}), "## a\n- x\n- n\n")
E("add after a sub line", "## a\n- x\n  - [ ] c\n## b", op("add", section=0, fields={"title": "n"}), "## a\n- x\n  - [ ] c\n- n\n## b")
E("add to the unnamed section", "제목: t\n## a", op("add", section=-1, fields={"title": "n"}), "제목: t\n- n\n## a")
E("add to an empty body", "", op("add", section=-1, fields={"title": "n"}), "- n")
E("add with every field", "## a", op("add", section=0, fields={
    "title": "가 #1", "checked": False, "milestone": True, "assignees": ["k", "l m"], "labels": ["b"], "start": "2026-03-01",
    "end": "2026-03-05", "priority": "mid", "progress": 10, "id": "x1", "after": ["w"], "link": "노트",
    "checks": [{"done": True, "text": "a"}, {"done": False, "text": "b"}], "notes": ["글"]}),
  "## a\n- [ ] ◆ 가 \\#1 [[노트]] @k @l_m #b 2026-03-01~2026-03-05 !보통 10% ^x1 <^w\n  - [x] a\n  - [ ] b\n  메모: 글")
E("add on a CRLF body", "## a\r\n- x\r\n", op("add", section=0, fields={"title": "n"}), "## a\r\n- x\r\n- n\r\n")
E("add with a bad date", "## a", op("add", section=0, fields={"title": "n", "end": "2026-02-30"}), "## a\n- n")
E("add to a section that does not exist", "## a", op("add", section=3, fields={"title": "n"}), None)
E("remove in the middle", "## a\n- x\n  - [ ] c\n  메모: m\n- y", op("remove", item=0), "## a\n- y")
E("remove the last item of the body", "## a\n- x\n- y", op("remove", item=1), "## a\n- x")
E("remove the only item", "## a\n- x\n", op("remove", item=0), "## a\n")
E("remove with a sub line at the end", "## a\n- x\n  메모: m", op("remove", item=0), "## a")
E("remove everything", "- x", op("remove", item=0), "")
# sections
E("section added", "## a\n- x", op("sectionAdd", name="새 열"), "## a\n- x\n## 새 열")
E("section added before the final newline", "## a\n- x\n", op("sectionAdd", name="새 열"), "## a\n- x\n## 새 열\n")
E("section added to an empty body", "", op("sectionAdd", name="새 열"), "## 새 열")
E("section with an empty name", "## a", op("sectionAdd", name="  "), None)
E("section renamed", "## 할 일\n- x", op("sectionRename", section=0, name="해야 할 일"), "## 해야 할 일\n- x")
E("section renamed with brackets", "[할 일]\n- x", op("sectionRename", section=0, name="해야"), "[해야]\n- x")
E("section renamed with extra spaces", "###   할 일   \n- x", op("sectionRename", section=0, name="가"), "###   가   \n- x")
E("section moved down", K, op("sectionMove", section=0, to=2), "## 진행 중\n- C\n## 완료\n- D\n## 할 일\n- A\n- B")
E("section moved up", K, op("sectionMove", section=2, to=0), "## 완료\n- D\n## 할 일\n- A\n- B\n## 진행 중\n- C")
E("section moved after meta", "제목: t\n## a\n- x\n## b\n- y", op("sectionMove", section=1, to=0), "제목: t\n## b\n- y\n## a\n- x")
E("section moved keeps the trailing newline", "## a\n- x\n## b\n- y\n", op("sectionMove", section=0, to=1), "## b\n- y\n## a\n- x\n")
E("section moved nowhere", K, op("sectionMove", section=1, to=1), None)
E("empty section removed", "## a\n## b\n- y", op("sectionRemove", section=0), "## b\n- y")
E("section with cards is not removed", "## a\n- x", op("sectionRemove", section=0), None)
# meta
E("title added", "## a", op("meta", key="title", value="T"), "제목: T\n## a")
E("view added after the title", "제목: T\n## a", op("meta", key="view", value="table"), "제목: T\n보기: 표\n## a")
E("zoom added between", "제목: T\n완료: 끝\n## a", op("meta", key="zoom", value="week"), "제목: T\n단위: 주\n완료: 끝\n## a")
E("view replaced", "보기: 보드\n## a", op("meta", key="view", value="timeline"), "보기: 타임라인\n## a")
E("meta removed", "제목: T\n## a", op("meta", key="title", value=None), "## a")
E("meta in an empty body", "", op("meta", key="view", value="table"), "보기: 표")
E("english key is kept", "view: board\n## a", op("meta", key="view", value="table"), "view: 표\n## a")
E("meta value in Korean", "## a", op("meta", key="zoom", value="분기"), "단위: 분기\n## a")
E("meta before items without a section", "- x", op("meta", key="title", value="T"), "제목: T\n- x")
E("meta with an invalid value", "## a", op("meta", key="view", value="영화"), None)
E("meta key that does not exist", "## a", op("meta", key="color", value="red"), None)
E("meta with an empty value line", "제목:\n## a", op("meta", key="title", value="T"), "제목:T\n## a".replace("제목:T", "제목:T"))
E("meta done", "## a\n## 배포", op("meta", key="done", value="배포"), "완료: 배포\n## a\n## 배포")
# foreign bodies
E("task list box ticked changes one character", "- [ ] a\n- [x] b", op("set", item=0, field="checked", value=True), "- [x] a\n- [x] b")
E("task list box unticked", "- [ ] a\n- [x] b", op("set", item=1, field="checked", value=False), "- [ ] a\n- [ ] b")
E("task list box ticked on CRLF", "- [ ] a\r\n- [x] b", op("set", item=0, field="checked", value=True), "- [x] a\r\n- [x] b")
E("task list box that is already ticked", "- [x] a", op("set", item=0, field="checked", value=True), None)
E("task list move normalises", "- [ ] a\n- [x] b", op("move", item=1, section=0, before=0), "## 할 일\n- [x] b\n- [ ] a\n## 완료")
E("task list title normalises", "- [ ] a\n- [x] b", op("set", item=0, field="title", value="A2"), "## 할 일\n- [ ] A2\n## 완료\n- [x] b")
E("task list box removed normalises", "- [ ] a", op("set", item=0, field="checked", value=None), "## 할 일\n- a\n## 완료")
E("task list normalises on CRLF", "- [ ] a\r\n- [ ] b", op("set", item=1, field="title", value="B"),
  "## 할 일\r\n- [ ] a\r\n- [ ] B\r\n## 완료")
E("task list keeps unknown sub lines", "- [ ] a\n  그냥 글\n- [x] b", op("set", item=0, field="title", value="A"),
  "## 할 일\n- [ ] A\n  그냥 글\n## 완료\n- [x] b")
E("task list add", "- [ ] a", op("add", section=1, fields={"title": "n", "checked": True}), "## 할 일\n- [ ] a\n## 완료\n- [x] n")
E("table priority normalises", "| 제목 | 상태 | 담당 |\n|---|---|---|\n| a | 할 일 | 김 |\n| b | 완료 | |",
  op("set", item=0, field="priority", value="high"), "## 할 일\n- a @김 !높음\n## 완료\n- b")
E("table with unknown lines keeps them", "| 제목 |\n|---|\n| a |\n\n안내", op("set", item=0, field="title", value="A"), "- A\n안내")
E("table that is not changed", "| 제목 |\n|---|\n| a |", op("set", item=0, field="title", value="a"), None)
E("table timeline dates", "| 작업 | 시작 | 마감 |\n|---|---|---|\n| a | 2026-03-01 | 2026-03-05 |",
  op("dates", item=0, start="2026-03-01", end="2026-03-09"), "- a 2026-03-01~2026-03-09", "timeline")
# a table whose rows are not grouped by section: item numbers are those of the parsed body
T = "| 제목 | 상태 |\n|---|---|\n| a | X |\n| b | Y |\n| c | X |"
E("table interleaved: move", T, op("move", item=1, section=0), "## X\n- a\n- c\n- b\n## Y")
E("table interleaved: move before", T, op("move", item=1, section=0, before=2), "## X\n- a\n- b\n- c\n## Y")
E("table interleaved: set the third row", T, op("set", item=2, field="title", value="C"), "## X\n- a\n- C\n## Y\n- b")
E("table interleaved: remove the second row", T, op("remove", item=1), "## X\n- a\n- c\n## Y")
E("table interleaved: dates of the second row", T, op("dates", item=1, start=None, end="2026-03-02"), "## X\n- a\n- c\n## Y\n- b 2026-03-02")
E("table interleaved: move the third row to Y", T, op("move", item=2, section=1), "## X\n- a\n## Y\n- b\n- c")
# nothing
E("unknown op", K, op("explode", item=0), None)
E("not an op", K, {"kind": None}, None)
E("item index of the wrong type", K, op("set", item="0", field="title", value="x"), None)

GEOMETRY = [
    ("day unit simple", "timeline", "## a\n- x 2026-03-10~2026-03-12\n- y 2026-03-11", "day", None),
    ("day unit with today inside", "timeline", "## a\n- x 2026-03-10~2026-03-12", "day", "2026-03-11"),
    ("week unit across weeks", "timeline", TIMELINE, "week", "2026-03-17"),
    ("week unit today near before", "timeline", "## a\n- x 2026-03-10~2026-03-20", "week", "2026-02-20"),
    ("week unit today far away", "timeline", "## a\n- x 2026-03-10~2026-03-20", "week", "2026-09-01"),
    ("month unit", "timeline", "## 1\n- x 2026-01-15~2026-04-10\n## 2\n- y 2026-05-01", "month", "2026-04-01"),
    ("quarter unit", "timeline", "## 1\n- x 2026-01-15~2026-08-10\n- ◆ m 2026-12-31", "quarter", "2027-01-20"),
    ("year end and leap day", "timeline", "## a\n- x 2023-12-30~2024-01-02\n- y 2024-02-28~2024-03-01", "day", None),
    ("leap year month unit", "timeline", "## a\n- x 2024-02-10~2024-03-05", "month", None),
    ("unnamed section and empty section", "timeline", "- u 2026-03-02\n## a\n## b\n- x 2026-03-03~2026-03-04\n- 날짜 없음", "day", "2026-03-02"),
    ("milestone and single end", "timeline", "## a\n- ◆ m 2026-03-31\n- e @k 2026-03-05", "week", "2026-03-31"),
    ("range end before start is one day", "timeline", "## a\n- x 2026-03-14~2026-03-10", "day", None),
    ("progress items and ids", "timeline", "## a\n- x 2026-03-01~2026-03-05 40% ^a\n- y 2026-03-04~2026-03-09 <^a", "day", "2026-03-04"),
    ("too long a span", "timeline", "## a\n- x 2020-01-01~2026-12-31", "day", None),
    ("no dates", "timeline", "## a\n- x\n- y", "week", "2026-03-01"),
    ("iso week 53", "timeline", "## a\n- x 2026-12-28~2027-01-03", "week", "2027-01-01"),
    ("week of a Sunday", "timeline", "## a\n- x 2026-03-15", "week", None),
]


def apply(body: str, edit: dict) -> str:
    return body[:edit["at"]] + edit["ins"] + body[edit["at"] + edit["del"]:]


BAD: list = []


def build() -> dict:
    out = {"parse": [], "read": [], "edit": [], "canonical": [], "geometry": []}
    for name, lang, body in PARSE:
        m = S.parse(body, lang)
        assert S.serialise(m) == body, name
        out["parse"].append({"name": name, "lang": lang, "body": body, "plain": S.plain(m)})
    for name, lang, body in READ:
        out["read"].append({"name": name, "lang": lang, "body": body, "plain": S.plain(S.read(body, lang))})
    for name, lang, body, o, want in EDITS:
        m = S.parse(body, lang)
        got = S.edit(m, o)
        have = None if got is None else apply(body, got)
        if have != want:
            BAD.append(f"{name}: {have!r} != {want!r}")
        out["edit"].append({"name": name, "lang": lang, "body": body, "op": o, "out": want})
    for name, lang, body, want in CANONICAL:
        got = S.canonical(S.parse(body, lang))
        if got != want:
            BAD.append(f"canonical {name}: {got!r} != {want!r}")
        out["canonical"].append({"name": name, "lang": lang, "body": body, "out": want})
    for name, lang, body, unit, today in GEOMETRY:
        m = S.parse(body, lang)
        got = S.geometry(m, unit, dt.date.fromisoformat(today) if today else None)
        case = {"name": name, "lang": lang, "body": body, "unit": unit, "today": today}
        case.update(got or {"bars": None, "todayX": None, "width": None})
        out["geometry"].append(case)
    return out


if __name__ == "__main__":
    data = build()
    if BAD:
        print("\n".join(BAD))
        sys.exit(1)
    path = ROOT / "tests" / "schedule_cases.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print({k: len(v) for k, v in data.items()}, path)
