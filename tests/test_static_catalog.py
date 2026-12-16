"""Static checks of the browser side of 그림과 표 (0.8.5): 설정 card, the 자료 browser, a table cited as evidence.
The screens live in imgread.js (the module of pictures), so no new file is served unchecked."""
import re

from test_static import BANNED, call_text, static_files

MODULE = "imgread.js"
MARK = "// --- 그림과 표 (0.8.5)"


def section() -> str:
    text = static_files()[MODULE]
    assert MARK in text
    return text[text.index(MARK):]


def test_the_module_is_imported_where_it_is_used():
    read = static_files()
    assert re.search(r'import \{[^}]*\bcatalogCard\b[^}]*\} from "\./imgread\.js";', read["settings.js"])
    assert "catalogCard(app, secs.catalog.card)" in read["settings.js"] and "catalog.load()" in read["settings.js"]
    assert re.search(r'import \{[^}]*\bopenCatalog\b[^}]*\} from "\./imgread\.js";', read["sources.js"])
    assert re.search(r'import \{[^}]*\bopenTable\b[^}]*\} from "\./imgread\.js";', read["cite.js"])
    for name in ("catalogCard", "openCatalog", "openTable"):
        assert re.search(rf"export (?:async )?function {name}\(", read[MODULE]), name


def test_the_card_comes_right_before_picture_reading():
    settings = static_files()["settings.js"]
    assert settings.index('["catalog", "그림과 표"') < settings.index('["pictures", "그림 읽기"')


def test_no_markup_is_injected_and_no_style_is_set():
    read = static_files()
    for name in (MODULE, "settings.js", "sources.js", "cite.js"):
        text = read[name]
        for banned in BANNED:
            assert banned not in text, (name, banned)
        assert not re.search(r"\bstyle\s*[:=]|\.style\b|<[a-z][^>]*\son[a-z]+=", text), name  # nor an inline handler
    assert "@import" not in read["cite.css"] and "url(" not in read["cite.css"]


def test_every_button_has_a_stable_key():
    text = static_files()[MODULE]
    calls = [m.start(1) for m in re.finditer(r"\bbtn(\()", text)] + [m.start(1) for m in re.finditer(r'\bh(\()\s*"button"', text)]
    assert len(calls) > 10
    for start in calls:
        call = call_text(text, start)
        assert '"data-key"' in call, call[:120]
    for start in (m.start(1) for m in re.finditer(r"\b(?:searchBox|switchControl)(\()", text)):
        assert "key" in call_text(text, start)
    for start in (m.start(1) for m in re.finditer(r'\bh(\()\s*"(?:select|input)"', section())):
        assert '"data-key"' in call_text(section(), start)


def test_the_words_are_korean_and_never_name_the_workplace():
    part = section()
    assert re.search(r"[가-힣]", part)
    assert "회사" not in part
    for name in ("sources.js", "cite.js"):
        added = static_files()[name]
        for line in added.splitlines():
            if "doc-items" in line or "isTable" in line or "문서 속" in line:
                assert "회사" not in line, (name, line)


def test_the_routes_are_the_servers():
    read = static_files()
    part = section()
    for route in ("/images/settings", "/images/rebuild", "/images/catalog", "/doc-tables", "/doc-tables/rows",
                  "/thumb?source=", "/file?source="):
        assert route in part, route
    assert "/doc-items/counts" in read["sources.js"]
    # what varies goes in the query string, encoded; the path is a route name
    assert "const enc = encodeURIComponent;" in part and "${enc(v)}" in part
    assert not re.search(r"/doc-tables/\$\{", part) and not re.search(r"/catalog/\$\{", part)


def test_the_card_says_what_the_design_says():
    part = section()
    for words in ("그림과 표 목록은 이 PC 안에서만 만들고 AI 모델을 부르지 않습니다. 그림을 모델이 읽는 것은 아래 ‘그림 읽기’에서 따로 동의합니다.",
                  "원본과 작은 그림", "작은 그림만", "작은 그림만 고르면 그림 읽기(모델)와 원본 보기를 쓸 수 없습니다.",
                  "그림 하나 최대 크기", "최대 화소 수", "아이콘으로 볼 가장 작은 변", "문서당 최대 그림 수", "전체 저장 한도",
                  "장식으로 뺀 그림", "프로젝트 폴더 안 ", "다시 만들기", "backup_warning", "now.ranges[key]"):
        assert words in part, words
    assert "confirmDialog(" in part[part.index("const rebuild"):part.index("const where")]


def test_the_browser_and_the_table_view():
    part = section()
    for words in ('role: "tablist"', 'role: "tab"', '"aria-selected"', "모든 자료", "더 보기", "원본 문서 열기", "그림 읽기 정보",
                  "슬라이드 ", "p.${", "행 × ", "잘림", "처음 ${num(rows.length)}행만 보입니다", "DEBOUNCE_MS", "loading: \"lazy\"",
                  "alt: picName(item)"):
        assert words in part, words
    table = part[part.index("export async function openTable"):]
    assert "dataTable(" in table and "slice(0, 500)" in table
    sources = static_files()["sources.js"]
    assert '"그림과 표…"' in sources and '"문서 속 그림과 표"' in sources and "docItemsOf(stats)" in sources


def test_a_table_cited_by_an_answer_opens_large():
    cite = static_files()["cite.js"]
    assert 'Number.isInteger(item?.table)' in cite and 'word: "표"' in cite and "openTable({" in cite
    assert "item.spec" in cite[cite.index("const tableLabel"):cite.index("const showTable")]
    assert "if (item?.image) { openPicture(item, entry); return; }" in cite  # pictures as before
