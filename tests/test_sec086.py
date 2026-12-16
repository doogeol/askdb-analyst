"""Fixes from the 0.8.6 security review: pictures held by waiting questions, one 장치 시험 at a time, a
resident number split by keyword marks in a shared conversation, the browser's long-word guard."""
from types import SimpleNamespace as NS

from askdb import chat_share, vectors, web
from test_static import static_files


def test_the_pictures_of_waiting_questions_are_counted_together():
    picture = NS(data=b"x" * 1000)
    hubs = {"a": NS(asks={"c1": NS(pictures=[picture, picture]), "c2": NS(pictures=[])}),
            "b": NS(asks={"c3": NS(pictures=None)})}
    assert web.held_picture_bytes(hubs) == 2000
    assert web.MAX_HELD_PICTURES >= 20 * 20_000_000 // 2 and "기다리고" in web.PICTURES_WAITING


def test_a_second_device_test_is_refused_while_one_runs():
    assert vectors._BENCH_RUNNING.acquire(blocking=False)
    try:
        found = vectors.benchmark("cpu", 4)
    finally:
        vectors._BENCH_RUNNING.release()
    assert found["ok"] is False and "이미 실행 중" in found["error"]


def test_a_resident_number_split_by_a_mark_is_hidden_in_the_shared_file():
    tally = chat_share._Tally()

    class Draw:
        counts = {"masks": 0}
        view = None

        def blocks(self, found):
            return "".join(block.get("text", "") for block in found if isinstance(block, dict))

    html = chat_share._turn(Draw(), tally, 1, {"question": "q", "text": "번호 {{n:900101}}-1234567 입니다"}, False, 0)
    assert "1234567" not in html and tally.masks >= 1


def test_the_browser_skips_auto_marks_in_long_unbroken_words():
    js = static_files()["keywords.js"]
    assert "const UNBROKEN = /\\S{300}/;" in js and "if (UNBROKEN.test(value)) return [];" in js
