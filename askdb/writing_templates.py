"""Built-in document templates. Project templates use these same fields in JSON."""
from __future__ import annotations

from . import feature_chapters as feature
from .engineering_forms import FORMS as ENGINEERING

# key, label, ordered sections, sentence style, tone, density, visual emphasis, numbering, preferred export, guidance
ROWS = [
    ("general", "일반", "", "기본", "기본", "기본", "자동", False, "md", ""),
    ("paper", "논문", "초록/서론/방법/결과/논의/결론/참고문헌", "서술형", "격식", "상세", "표와 그림", True, "docx",
     "근거에 번호를 붙이고 논의에서 해석과 한계를 구분합니다."),
    ("technical", "기술 보고서", "요약/배경/분석/결과/결론·권고/부록", "서술형", "격식", "상세", "표와 그림", True, "docx",
     "검증한 사실과 권고를 구분하고 근거와 조회문은 부록에 둡니다."),
    ("business", "업무 보고(개조식)", "핵심 결론/현황/향후 계획", "개조식", "격식", "간결", "표", False, "docx",
     "결론, 현재 실적과 다음 계획을 한 장에 정리합니다."),
    ("executive", "경영진 요약(원페이저)", "결론/핵심 지표/위험/결정 필요 사항", "개조식", "격식", "간결", "지표", False, "docx",
     "결론과 핵심 수치를 먼저 보여 주고, 위험과 필요한 결정을 한 쪽에 정리합니다."),
    ("slides", "PPT 발표 보고", "핵심 메시지/근거/제안", "개조식", "기본", "간결", "표와 그림", False, "pptx",
     "한 장에 결론 하나와 요점 세 가지 이내로 구성합니다. 긴 설명은 발표자 노트로 보냅니다."),
    ("wiki", "웹 문서(위키형)", "개요/상세/관련 자료", "서술형", "쉬운 말", "상세", "링크", False, "html",
     "목차에서 본문으로 바로 이동하고 예외 사항과 관련 자료를 따로 볼 수 있습니다."),
    ("meeting", "회의록·이슈 정리", "안건/논의/결정/실행 항목", "개조식", "기본", "간결", "일정", False, "docx",
     "확정한 일과 보류한 일을 구분하고 담당자와 기한을 실행표에 정리합니다."),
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
ROWS.extend((key, form.name, "/".join(s.title for s in form.sections), form.syntax, form.tone, "상세", "표",
             True, form.export, form.hint) for key, form in ENGINEERING.items())
ROWS.append((feature.KEY, feature.NAME, "/".join(c.title for c in feature.CHAPTERS),
             "서술형", "격식", "상세", "표와 그림", True, "docx", feature.HINT))
BUILTIN = {key: dict(id=key, name=label, sections=sections.split("/") if sections else [], syntax=syntax, tone=tone,
                     density=density, visual=visual, numbered=numbered, export=export, hint=hint)
           for key, label, sections, syntax, tone, density, visual, numbered, export, hint in ROWS}
OPTIONS = {key: list(dict.fromkeys(t[key] for t in BUILTIN.values())) for key in ("syntax", "tone", "density", "visual", "export")}

# Each role drives the reading hierarchy (chat, Word, HTML); each instruction describes that
# section's job to the writer. Only these trusted rules, never fields imported in a JSON file.
RECIPES = {
    "general": (),
    "paper": (
        ("abstract", "연구 질문, 방법, 핵심 결과와 한계를 한 문단으로 압축합니다."),
        ("context", "기존 지식과 이번에 확인할 질문을 구분합니다."),
        ("method", "대상, 기간, 선정 기준과 분석 방법을 재현 가능한 순서로 적습니다."),
        ("evidence", "관측값과 단위를 표로 제시하고 본문에는 주요 차이만 적습니다."),
        ("analysis", "해석, 다른 설명 가능성, 한계를 문단으로 나눕니다."),
        ("decision", "연구 질문에 답하되 자료가 허용하는 범위를 넘지 않습니다."),
        ("references", "본문에서 사용한 출처만 인용 번호 순으로 한 줄씩 적습니다.")),
    "technical": (
        ("lead", "검증 대상, 관측한 증상과 권고를 세 문장 이내로 씁니다."),
        ("context", "적용 범위와 정상 동작 기준을 먼저 밝힙니다."),
        ("method", "재현 순서와 원인 가설을 구분합니다. 미검증 가설을 명시합니다."),
        ("evidence", "기대값과 실측값, 차이를 같은 단위로 대조합니다."),
        ("action", "적용할 변경, 재검증 기준과 되돌릴 조건을 분리합니다."),
        ("references", "확인에 필요한 환경, 로그와 근거 위치만 남깁니다.")),
    "business": (
        ("lead", "제목 바로 아래에 성과나 막힌 일을 한 줄로 적습니다."),
        ("evidence", "계획, 실적, 차이를 한 표에 놓고 원인은 짧게 덧붙입니다."),
        ("action", "할 일마다 담당과 기한을 함께 적고, 지원이 필요한 일을 구분합니다.")),
    "executive": (
        ("lead", "지금 내릴 판단과 이유를 첫 문장 하나에 담습니다."),
        ("metrics", "지표명, 값과 단위, 비교 기준을 짧은 표로 만듭니다. 확인된 지표만 최대 다섯 개 씁니다."),
        ("risk", "판단을 바꿀 위험과 영향을 한 항목에 하나씩 적습니다."),
        ("decision", "승인할 대상, 결정 시점, 미룰 때의 영향을 명시합니다.")),
    "slides": (
        ("lead", "가장 중요한 변화 또는 결론 하나를 제목에 씁니다. 비교 대상과 단위를 붙입니다."),
        ("evidence", "결론을 지지하는 수치와 범위를 제시합니다. 표나 그림은 한 장에 하나만 두고 행을 낭독하지 않습니다."),
        ("action", "다음 행동, 담당과 기한 또는 요청할 결정을 적습니다. 미정인 사실을 확정하지 않습니다.")),
    "wiki": (
        ("lead", "누구에게 필요한 문서인지와 답을 두 문장으로 적습니다."),
        ("detail", "찾아 읽기 쉽도록 주제별 ### 소제목을 달고 예외는 인용문으로 분리합니다."),
        ("references", "확인된 관련 노트와 출처를 용도별로 연결합니다.")),
    "meeting": (
        ("agenda", "회의에서 판단할 질문을 안건별로 한 줄씩 씁니다."),
        ("context", "합의한 근거와 이견을 구분하고 대화 순으로 옮겨 적지 않습니다."),
        ("decision", "확정 사항과 보류 사항을 분리합니다. 제안과 합의를 구분합니다."),
        ("action", "할 일, 담당, 기한, 상태를 열로 둔 표를 만듭니다. 정해지지 않은 칸은 미정으로 둡니다.")),
    "mail": (
        ("lead", "현재 요청과 마지막으로 합의된 내용을 먼저 씁니다."),
        ("people", "표에 확인된 역할과 책임만 적고 주소는 숨깁니다."),
        ("evidence", "이슈별 최근 상태와 미해결 질문을 나란히 둡니다."),
        ("timeline", "날짜순으로 변동 사항만 적습니다. 인용된 이전 메일은 중복 집계하지 않습니다."),
        ("detail", "확인된 발신과 회신 관계만 연결합니다."),
        ("action", "미회신이나 지연이 미치는 영향과 필요한 후속 행동을 짝지어 적습니다.")),
    "data": (
        ("question", "비교 대상과 지표가 드러나는 분석 질문 하나를 씁니다."),
        ("method", "기간, 표본 수, 제외 조건, 집계 단위와 분모를 명시합니다."),
        ("evidence", "하나의 표나 차트에 비교값을 모으고 가장 큰 차이를 한 문장으로 적습니다."),
        ("analysis", "관측된 관계와 추정 원인을 구분합니다. 상관관계만으로 인과를 단정하지 않습니다."),
        ("risk", "누락, 표본 편향과 적용할 수 없는 범위를 밝힙니다.")),
    "compare": (
        ("context", "비교할 대안과 공통 기준을 먼저 정합니다."),
        ("matrix", "대안은 열, 기준은 행으로 둡니다. 비용, 제약과 효과는 같은 단위로 맞춥니다."),
        ("decision", "선택한 대안과 이유, 선택이 달라지는 조건을 함께 씁니다.")),
    "guide": (
        ("lead", "끝냈을 때 보이는 결과를 한 문장으로 씁니다."),
        ("checklist", "시작 전에 필요한 자료, 도구와 권한을 체크 목록으로 정리합니다."),
        ("steps", "번호 한 개에 동작 하나만 넣고 단계마다 성공 여부를 확인할 방법을 씁니다."),
        ("risk", "되돌리기 어려운 조작과 주의할 조건을 분리합니다."),
        ("remedy", "증상, 원인, 조치 순으로 찾아볼 수 있게 씁니다.")),
    "faq": (
        ("qa", "실제 질문을 ### 소제목으로 각각 쓰고, 답은 결론부터 두 문장 이내로 씁니다."),
        ("references", "더 알아볼 자료를 질문과 연결해 짧게 소개합니다.")),
    "study": (
        ("concept", "핵심 용어와 정의를 한 쌍씩 나눕니다."),
        ("example", "한 가지 사례에서 개념을 적용하는 과정을 보여 줍니다."),
        ("lead", "기억할 관계만 남기고 앞의 정의를 복사하지 않습니다."),
        ("question", "스스로 풀 문제를 번호로 나누고 풀이와 떨어뜨립니다.")),
    "experiment": (
        ("question", "반증할 수 있는 예상과 합격 기준을 적습니다."),
        ("method", "환경과 고정 조건, 바꾸는 변수를 구분합니다."),
        ("steps", "다시 실행할 수 있도록 순서대로 번호를 붙입니다."),
        ("evidence", "예상값, 실측값, 차이를 시험 항목별로 나란히 씁니다."),
        ("decision", "기준별 통과, 실패, 미확인을 표로 표시하고 근거를 붙입니다.")),
    "custom": (
        ("lead", "독자가 먼저 알아야 할 내용을 한 문단으로 전합니다."),
        ("detail", "주제별로 근거와 설명을 묶습니다."),
        ("action", "마지막에 판단이나 다음 행동을 정리합니다.")),
}
RECIPES.update({key: tuple((s.role, s.tip) for s in form.sections) for key, form in ENGINEERING.items()})
COLUMNS = {key: {s.title: s.columns for s in form.sections if s.columns} for key, form in ENGINEERING.items()}
RECIPES[feature.KEY] = tuple((c.role, c.tip) for c in feature.CHAPTERS)
COLUMNS[feature.KEY] = {c.title: c.columns for c in feature.CHAPTERS}
GROUPS = {
    "상세 명세": (feature.KEY,),
    "일반·업무": ("general", "business", "executive", "slides", "meeting", "mail"),
    "분석·검증": ("technical", "paper", "data", "compare", "experiment"),
    "안내·학습": ("wiki", "guide", "faq", "study"),
}
ALIASES = {
    feature.KEY: feature.ALIAS,
    "paper": "연구 논문 paper", "technical": "technical report 기술 문서", "business": "보고서",
    "executive": "한 쪽 one pager", "slides": "파워포인트 프레젠테이션 슬라이드 powerpoint pptx",
    "wiki": "wiki", "meeting": "회의 메모 minutes", "mail": "email", "guide": "매뉴얼 설명서 사용법",
    "data": "분석 보고서", "experiment": "실험 시험 테스트 test", "faq": "자주 묻는 질문",
}
COMPACT = frozenset({"executive", "business", "meeting", "slides", "compare", "faq", "study"})


def index(menus):
    """Chooser-only metadata never enters stored answers, custom JSON or model prompts."""
    groups = {key: group for group, keys in GROUPS.items() for key in keys}
    return {key: {"group": form.group if (form := ENGINEERING.get(key)) else groups.get(key, "내 양식"),
                  "aliases": form.aliases if form else ALIASES.get(key, ""), "example": bool(form) or key == feature.KEY}
            for key in menus}


def layout(model):
    """The theme name is always one of our keys. Never interpolate a project-defined style into CSS."""
    if not isinstance(model, dict):
        return "general"
    key = model.get("id")
    if isinstance(key, str) and key in BUILTIN:
        return key
    base = model.get("layout")
    return base if isinstance(base, str) and base in BUILTIN else "custom"


def result_section(model, result):
    """The query table belongs only in the corresponding section of a supported form."""
    if not model or not result or model.get("preserve_text") or not result.get("rows") or not result.get("columns"):
        return None
    target = {"data": "결과", "technical": "결과", "experiment": "결과", "executive": "핵심 지표",
              "business": "현황", "compare": "장단점"}.get(layout(model))
    return target if target in model.get("sections", []) else None


def parts(model):
    key = layout(model)
    known = dict(zip(BUILTIN[key]["sections"], RECIPES[key]))
    out = {}
    sections = model.get("sections")
    if not isinstance(sections, list):
        return {}
    limit = len(feature.CHAPTERS) if key == feature.KEY else 20
    for index, title in enumerate(sections[:limit]):
        if not isinstance(title, str) or not title.strip() or len(title) > 60:
            continue
        role, tip = known.get(title, ("lead" if not index else "detail", "지정한 주제와 관련된 내용만 씁니다."))
        out[title] = {"role": role, "tip": tip}
        if cols := COLUMNS.get(key, {}).get(title):
            out[title]["columns"] = cols
        if key == feature.KEY and (chapter := feature.BY_TITLE.get(title)):
            out[title]["topics"] = [heading for heading, _ in chapter.topics]
            out[title]["group"] = feature.GROUPS[feature.CHAPTERS.index(chapter) // 4]
            if chapter.diagram:
                out[title]["diagram"] = chapter.diagram
    return out
