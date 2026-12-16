"""The direct connection's screen (설정 → AI 연결), read as text. The behaviour is checked in the browser."""
import re

from test_static import static_files


def text(name: str) -> str:
    return static_files()[name]


def test_the_form_has_every_field_and_the_warning():
    settings = text("settings.js")
    for words in ("https://llm.example.com/v1", "키를 보낼 헤더", "모델 ID (한 줄에 하나)",
                  "목록 불러오기", "기본 모델", "CA 파일 경로", "내부망 http 허용", "추론 강도 단계 보내기 (서버가 지원할 때만)",
                  "http는 키와 질문이 암호화되지 않은 채 전송됩니다. 내부망에서만 쓰세요.",
                  "주소가 바뀌어 API 키를 다시 입력해야 합니다", "바꾸기", "지우기", "저장됨"):
        assert words in settings, words
    assert "직접 연결" in settings and "외부 전송" in settings


def test_the_key_is_never_filled_from_the_server():
    settings = text("settings.js")
    assert 'type: "password"' in settings and 'autocomplete: "new-password"' in settings
    assert "secret: \"\"" in settings  # the typed key starts empty and is emptied after a save
    assert "d.secret = \"\"" in settings
    # only last4 of what the server says is ever shown, never a value
    assert "last4" in settings and "slice(-4)" in settings
    assert not re.search(r"secret\.(value|key|text)\b", settings)


def test_the_requests_follow_the_contract():
    settings = text("settings.js")
    for call in ('"/api/settings/direct", "PUT"', '"/api/settings/direct/secret", "PUT"', '"/api/settings/direct/secret", "DELETE"',
                 '"/api/settings/direct/models", "POST"', '"/api/settings/direct/consent", "POST", { host }',
                 '{ backend: "direct"'):
        assert call in settings, call
    save = settings[settings.index("async function saveDirect"):settings.index("async function save()")]
    assert save.index('"/api/settings/direct", "PUT"') < save.index('"/api/settings/direct/secret", "PUT"') \
        < save.index("askConsent(") < save.index('{ backend: "direct"')


def test_consent_comes_first_and_the_test_waits_for_it():
    settings = text("settings.js")
    assert "데이터 전송 동의" in settings and "동의하고 사용" in settings
    assert "조직 규정상 보내도 되는 곳인지 확인하세요." in settings
    assert "먼저 데이터 전송 동의가 필요합니다." in settings and "consent?.host === d.host" in settings
    assert '["D1", "주소 연결"], ["D2", "인증"], ["D3", "모델 확인"]' in settings
    assert "confirmDialog" in settings and "API 키 지우기" in settings


def test_the_effort_control_is_hidden_for_a_direct_model_without_levels():
    models = text("models.js")
    assert "effortButton.hidden = noLevels" in models and '"direct"' in models
    assert "aria-disabled" in models  # OpenCode keeps the disabled button


def test_nothing_new_shows_a_brand_name():
    source = text("settings.js")[text("settings.js").index("const DIRECT_STEPS"):]
    assert not re.search(r"openai|gpt|gemini|azure|mistral|llama", source, re.I)


def test_a_saved_setting_makes_the_picker_read_the_catalog_again():
    # found in the browser: effort turned on in 설정 did not show in the picker until the 20 s window had passed
    settings, models = text("settings.js"), text("models.js")
    assert "export function stale()" in models and "loadedAt = 0" in models
    assert settings.count("models.stale();") == settings.count("await app.loadStatus();\n")


def test_no_company_word_in_visible_static_text():
    """The word 회사 is not shown anywhere in the screens (the allow-list is empty)."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "askdb" / "static"
    hits = [p.name for pat in ("*.js", "*.html") for p in root.glob(pat) if "회사" in p.read_text(encoding="utf-8")]
    assert hits == []
