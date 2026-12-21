"""Built-in document templates. Project templates use these same fields in JSON."""
from __future__ import annotations

# key, label, ordered sections, sentence style, tone, density, visual emphasis, numbering, preferred export, guidance
ROWS = [
    ("general", "일반", "", "기본", "기본", "기본", "자동", False, "md", ""),
    ("paper", "논문", "초록/서론/방법/결과/논의/결론/참고문헌", "서술형", "격식", "상세", "표와 그림", True, "docx",
     "근거에 번호를 붙이고 논의에서 해석과 한계를 구분합니다."),
    ("technical", "기술 보고서", "요약/배경/분석/결과/결론·권고/부록", "서술형", "격식", "상세", "표와 그림", True, "docx",
     "검증한 사실과 권고를 구분하고 근거와 조회문은 부록에 둡니다."),
    ("business", "업무 보고(개조식)", "핵심 결론/현황/향후 계획", "개조식", "격식", "간결", "표", False, "docx",
     "제목 다음에 결론을 쓰고 ○와 하위 목록으로 한 장에 정리합니다."),
    ("executive", "경영진 요약(원페이저)", "결론/핵심 지표/위험/결정 필요 사항", "개조식", "격식", "간결", "지표", False, "docx",
     "결론 한 줄과 확인된 핵심 지표 카드 3~5개로 한 쪽을 구성합니다."),
    ("slides", "PPT 발표 보고", "핵심 메시지/근거/제안", "개조식", "기본", "간결", "표와 그림", False, "pptx",
     "절마다 슬라이드 한 쪽입니다. 제목과 핵심 문장 세 줄, 시각 자료 하나를 넣고 --- 로 쪽을 나눕니다."),
    ("wiki", "웹 문서(위키형)", "개요/상세/관련 자료", "서술형", "쉬운 말", "상세", "링크", False, "html",
     "소제목, 강조 인용과 내부 문서 링크를 쓰고 요약과 상세를 구분합니다."),
    ("meeting", "회의록·이슈 정리", "안건/논의/결정/실행 항목", "개조식", "기본", "간결", "일정", False, "docx",
     "담당, 기한, 상태를 표에 쓰고 일정이 있으면 timeline 블록을 넣습니다."),
    ("mail", "메일·이슈 분석 리포트", "핵심 요약/담당자별 역할/이슈와 최근 진행/시간순 진행/스레드 흐름/위험과 다음 행동",
     "개조식", "기본", "상세", "일정", False, "html", "주소를 숨기고 확인된 역할과 회신 관계만 다룹니다."),
    ("data", "데이터 분석 리포트", "질문/방법·데이터 범위/결과/해석/한계", "서술형", "기본", "상세", "표와 그림", True, "html",
     "결과에는 표와 차트를 두고 SQL은 근거 영역에만 둡니다."),
    ("compare", "비교·검토표", "선택지와 기준/장단점/추천과 근거", "개조식", "기본", "간결", "표", False, "docx",
     "선택지별로 같은 기준을 적용해 하나의 비교표를 만듭니다."),
    ("guide", "가이드·절차서", "목적/준비물/절차/주의/문제 해결", "서술형", "쉬운 말", "상세", "순서도", True, "html",
     "절차는 번호 목록으로 쓰고 화면 예시를 넣을 위치를 표시합니다."),
    ("faq", "FAQ·Q&A", "질문과 답변/관련 자료", "서술형", "쉬운 말", "간결", "링크", False, "html",
     "질문 각각에 짧게 답하고 관련 자료 링크를 덧붙입니다."),
    ("study", "학습 노트", "핵심 개념/예시/요약/확인 문제", "서술형", "쉬운 말", "상세", "자동", False, "md",
     "익숙한 예시와 스스로 답해 볼 짧은 문제를 포함합니다."),
    ("experiment", "검증·실험 보고", "가설/조건/절차/결과/판정", "서술형", "격식", "상세", "표", True, "docx",
     "조건과 절차를 명시하고 확인한 통과·실패를 판정 표에 정리합니다."),
    ("custom", "사용자 정의", "요약/본문/마무리", "기본", "기본", "기본", "자동", False, "md",
     "양식 관리에서 이 틀을 복사해 절과 문체를 정할 수 있습니다."),
]
BUILTIN = {key: dict(id=key, name=label, sections=sections.split("/") if sections else [], syntax=syntax, tone=tone,
                     density=density, visual=visual, numbered=numbered, export=export, hint=hint)
           for key, label, sections, syntax, tone, density, visual, numbered, export, hint in ROWS}
OPTIONS = {key: list(dict.fromkeys(t[key] for t in BUILTIN.values())) for key in ("syntax", "tone", "density", "visual", "export")}
