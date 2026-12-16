"""설정 › 그림 읽기: the card says why it is stuck (view.reason), acts per phase, and offers 그림 1장 읽어 보기."""
import re

from askdb import web
from test_static import BANNED

SOURCE = (web.STATIC / "imgread.js").read_text(encoding="utf-8")
PHASES = ("idle", "consent", "connection", "running", "paused", "failed", "done")
ACTIONS = ("pause", "start", "resume", "retry", "agree", "settings")


def card_source() -> str:
    start = SOURCE.index("export function pictureCard")
    end = SOURCE.index("export ", start + len("export function pictureCard"))
    return SOURCE[start:end]


def test_every_phase_has_a_callout_kind():
    found = re.search(r"const PHASE_KIND = \{([^}]*)\}", SOURCE)
    assert found, "no phase→callout-kind mapping"
    mapping = dict(re.findall(r"(\w+): \"(\w+)\"", found.group(1)))
    assert set(mapping) == set(PHASES)
    assert set(mapping.values()) <= {"info", "warn", "crit", "good"}
    assert mapping["failed"] == "crit" and mapping["done"] == "good"


def test_status_block_renders_reason_and_phase():
    card = card_source()
    assert '"data-img": "reason"' in card and "view?.reason" in card
    assert '"data-img-phase": phase' in card
    assert 'role: "status"' in card and '"aria-live": "polite"' in card
    assert "view?.title" in card and "view?.lines" in card


def test_every_action_is_handled():
    card = card_source()
    for action in ACTIONS:
        assert f'action === "{action}"' in card, action
    for label in ("멈추기", "지금 읽기", "이어서 읽기", "다시 시도", "동의하고 켜기…", "설정 › AI 연결에서 그림을 읽는 모델을 고르세요."):
        assert label in card, label
    for key in ("img-pause", "img-start", "img-retry", "img-agree-open"):
        assert f'"{key}"' in card, key


def test_try_one_picture():
    card = card_source()
    assert '"/reading/try"' in card
    assert "그림 1장 읽어 보기" in card and '"img-try"' in card
    assert "그림 1장을 읽는 중…" in card
    assert "보낸 것: " in card and "결과: " in card and "오류: " in card


def test_polls_while_the_job_or_the_trial_runs():
    card = card_source()
    assert "POLL_MS = 3000" in SOURCE
    assert 'now?.trial?.state === "running"' in card
    assert 'now?.job?.state === "running"' in card
    assert 'app.state.view === "settings"' in card
    assert "setTimeout(load, POLL_MS)" in card


def test_trial_block_never_shows_the_picture():
    card = card_source()
    assert 'h("img"' not in card
    assert "thumb(" not in card and "openPicture(" not in card


def test_no_banned_tokens_and_no_word():
    for banned in BANNED:
        assert banned not in SOURCE, banned
    assert "회사" not in SOURCE
