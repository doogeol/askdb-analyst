"""설정 › 그림 읽기, faster: what to send (speed.kinds + triage), 속도 controls, pace while running, 느림 감지,
the recent strip, and 이 그림 지금 읽기 in the picture dialog."""
from askdb import web
from test_static import BANNED

SOURCE = (web.STATIC / "imgread.js").read_text(encoding="utf-8")
CSS = (web.STATIC / "cite.css").read_text(encoding="utf-8")


def card_source() -> str:
    start = SOURCE.index("export function pictureCard")
    end = SOURCE.index("export ", start + len("export function pictureCard"))
    return SOURCE[start:end]


def picture_source() -> str:
    start = SOURCE.index("export async function openPicture")
    end = SOURCE.index("export ", start + len("export async function openPicture"))
    return SOURCE[start:end]


def test_kinds_come_from_speed_kinds_and_put_policy():
    card = card_source()
    assert "무엇을 모델에게 읽힐까요" in card
    assert "speed.kinds" in card and "put({ policy: { [k.id]: next } })" in card
    assert '"data-img": "kinds"' in card
    assert "켜면 사진을 짧게 설명합니다(끄면 건너뜀)" in SOURCE and 'k.id === "photo"' in card


def test_triage_line_shows_before_starting():
    card = card_source()
    assert "view?.triage" in card and '"data-img": "triage"' in card
    assert "kindsBlock(speed, now.view)" in card


def test_speed_controls_send_every_setting():
    card = card_source()
    assert "속도" in card
    for body in ("put({ parallel: Number(e.target.value) })", "put({ batch: next })", "put({ reuse: next })",
                 "put({ side: Number(e.target.value) })", "put({ prefetch: next })", "{ second: next, on: false }"):
        assert body in card, body
    for label in ("동시에 보내기", "묶음 읽기 (작은 그림 여러 장을 한 번에)", "같은 그림 재사용", "이중 확인 (도표만, 느려짐)",
                  "보내는 크기", "기본 (긴 변 1024px)", "작게 (긴 변 768px, 빠름)", "미리 모두 읽기"):
        assert label in card, label
    assert "limits.parallel_most" in card and "limits.sides" in card
    assert "그림이 50장보다 많으면 기본은 꺼짐" in SOURCE


def test_progress_shows_rate_eta_per_picture_and_waiting():
    card = card_source()
    for field in ("job.rate", "job.eta_seconds", "job.per_picture", "job.waiting_seconds"):
        assert field in card, field
    assert '"data-img": "speed"' in card and 'h("progress"' in card
    assert "value: job.total ? String(job.done || 0)" in card
    assert "분당 " in card and "남은 시간 " in card and "한 장 평균 " in card and "요청 한도: " in card
    assert '"1분 미만"' in SOURCE and "`약 ${" in SOURCE


def test_slow_callout_handles_every_action():
    card = card_source()
    assert "now.view?.slow" in card and '"data-img": "slow"' in card and 'role: "status"' in card
    for action in ("batch", "smaller", "kinds", "parallel", "connection"):
        assert f'id === "{action}"' in card, action
    assert "put({ batch: true })" in card and "put({ side: 768 })" in card
    assert "Math.min((speed.parallel || 1) * 2, most)" in card
    assert "focusKinds()" in card and "goConnection()" in card
    assert 'getElementById("set-ai")' in SOURCE


def test_recent_strip_uses_job_recent():
    card = card_source()
    assert "recentStrip(app.state.id, job.recent)" in card
    assert '"data-img": "recent"' in SOURCE and "/file?source=" in SOURCE
    assert "img-recent-desc" in SOURCE and "-webkit-line-clamp" in CSS  # cut in CSS, not in JS


def test_read_now_in_the_picture_dialog():
    pic = picture_source()
    assert "/reading/now" in pic and "이 그림 지금 읽기" in pic
    assert "shas: [" in pic
    assert '["read", "agreed", "conflict"].includes(info.status)' in pic
    assert "읽는 중입니다. 끝나면 다시 열어 보세요." in pic and "error.message" in pic


def test_new_parts_have_css():
    for cls in ("img-set", "img-check", "img-triage", "img-recent", "img-recent-pic", "img-recent-word", "img-slow-actions"):
        assert f".{cls}" in CSS, cls


def test_no_banned_tokens_and_no_word():
    for banned in BANNED:
        assert banned not in SOURCE, banned
    assert ".style." not in SOURCE and "style=" not in SOURCE
    assert "회사" not in SOURCE
