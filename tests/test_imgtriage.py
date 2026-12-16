"""Triage before the picture-reading model (askdb/imgtriage.py): kinds, actions under the toggles, and the
cheap pixel statistics."""
import io
import json
import random
import time

import pytest

from askdb import imgtools, imgtriage
from tests.imgsynth import picture

try:
    from PIL import Image, ImageDraw
except ImportError:  # the shipped app has no Pillow; the tests that draw with it are skipped
    Image = ImageDraw = None

needs_pil = pytest.mark.skipif(Image is None, reason="Pillow is not installed")
DEFAULT = imgtriage.POLICY_DEFAULT


def _rgb_png(width, height, pixel):
    return imgtools.png_encode(width, height, 3, bytes(c for y in range(height) for x in range(width)
                                                       for c in pixel(x, y)))


def _noise_png(width=200, height=150, seed=3):
    rng = random.Random(seed)
    return _rgb_png(width, height, lambda x, y: (rng.randrange(256), (x * 255) // width, rng.randrange(256)))


def _paragraph_words(count=60, per_line=6, left=20, seed=5):
    rng = random.Random(seed)
    vocab = ["the", "signal", "clock", "reset", "register", "value", "when", "enable", "회로", "전압", "data",
             "timing", "12", "3.3V", "output", "input", "mode", "설정"]
    words, x, y = [], left, 10
    for i in range(count):
        if i and i % per_line == 0:
            x, y = left + (30 if (i // per_line) % 5 == 0 else 0), y + 24  # a paragraph indent now and then
        t = rng.choice(vocab)
        words.append({"t": t, "x": x, "y": y, "w": len(t) * 9, "h": 16})
        x += len(t) * 9 + 8
    return words


def _grid_words(cols=4, rows=6):
    return [{"t": f"R{r}C{c}", "x": 20 + c * 150, "y": 10 + r * 30, "w": 40, "h": 16}
            for r in range(rows) for c in range(cols)]


# --- policy -------------------------------------------------------------------------------------------------

def test_policy_defaults_and_junk():
    assert imgtriage.policy_of(None) == DEFAULT
    assert imgtriage.policy_of("x") == DEFAULT
    got = imgtriage.policy_of({"photo": True, "scan": "yes", "structure": 0, "other": True})
    assert got == {"structure": True, "screenshot": False, "photo": True, "scan": False}
    assert set(imgtriage.POLICY_KEYS) <= set(imgtriage.KINDS) and set(imgtriage.KIND_WORDS) == set(imgtriage.KINDS)


# --- decoration ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("item", [
    {"format": "png", "width": 16, "height": 16, "bytes": 300},
    {"format": "png", "width": 300, "height": 300, "bytes": 1500},
    {"format": "png", "width": 1200, "height": 60, "bytes": 50_000},
    {"format": "jpg", "width": 400, "height": 300, "bytes": 40_000, "repeats": 3},
    {"format": "png", "width": 400, "height": 300, "class": "decoration"},
])
def test_decoration(item):
    got = imgtriage.decide(item, DEFAULT)
    assert (got["kind"], got["action"]) == ("decoration", "skip")


def test_repeat_reason_names_the_count():
    assert imgtriage.kind_of({"width": 400, "height": 300, "repeats": 7}) == ("decoration", "7개 문서에 되풀이(로고)")
    assert imgtriage.kind_of({"width": 400, "height": 300, "repeats": 2})[0] == "structure"


def test_few_colours_small_is_decoration():
    feats = {"colours": 2, "background": 0.9, "white": 0.9, "edges": 0.01, "saturation": 0, "flat_share": 1}
    assert imgtriage.kind_of({"format": "png", "width": 150, "height": 100, "bytes": 5000}, feats)[0] == "decoration"


def test_small_vector_file_is_not_decoration_by_bytes():
    assert imgtriage.kind_of({"format": "emf", "width": 400, "height": 300, "bytes": 1200})[0] == "structure"


# --- photo --------------------------------------------------------------------------------------------------

def test_photo_without_words():
    feats = imgtriage.features(_noise_png(), "png", 200, 150)
    assert feats and feats["colours"] > 2000 and feats["background"] < 0.25
    item = {"format": "png", "width": 200, "height": 150, "bytes": 90_000, "words": [], "ocr_done": True}
    got = imgtriage.decide(item, DEFAULT, feats)
    assert (got["kind"], got["action"], got["why"]) == ("photo", "skip", "글자 없는 사진")
    assert imgtriage.decide(item, {**DEFAULT, "photo": True}, feats)["action"] == "model"


def test_jpg_without_known_ocr_stays_structure():
    item = {"format": "jpg", "width": 800, "height": 600, "bytes": 90_000, "words": "[]"}
    assert imgtriage.kind_of(item)[0] == "structure"
    assert imgtriage.kind_of({**item, "ocr_done": True})[0] == "photo"
    assert imgtriage.kind_of({**item, "class": "photo"})[0] == "photo"


# --- text, tables, scans, screenshots --------------------------------------------------------------------

def test_rich_clean_words_are_text():
    words = _paragraph_words()
    item = {"format": "png", "width": 900, "height": 300, "bytes": 60_000, "words": words, "ocr_done": True}
    assert imgtriage.decide(item, DEFAULT) == {"kind": "text", "action": "ocr", "why": "글자가 많고 깨끗함(OCR로 충분)",
                                               "rev": imgtriage.TRIAGE_REV}
    assert imgtriage.kind_of({**item, "words": json.dumps(words)})[0] == "text"  # JSON text is read as well


def test_garbage_words_are_not_text():
    words = [{**w, "t": "|~^"} for w in _paragraph_words()]
    assert imgtriage.kind_of({"width": 900, "height": 300, "words": words, "ocr_done": True})[0] == "structure"


def test_scattered_labels_are_not_text():
    rng = random.Random(9)
    words = [{"t": "label", "x": rng.randrange(0, 900), "y": i * 20, "w": 45, "h": 16} for i in range(50)]
    assert imgtriage.kind_of({"width": 1000, "height": 1000, "words": words, "ocr_done": True})[0] == "structure"


def test_word_grid_is_structure():
    item = {"format": "png", "width": 700, "height": 220, "bytes": 30_000, "words": _grid_words(), "ocr_done": True}
    got = imgtriage.decide(item, DEFAULT)
    assert (got["kind"], got["action"], got["why"]) == ("structure", "model", "표처럼 칸이 맞춰진 글자")
    assert imgtriage.decide(item, {**DEFAULT, "structure": False})["action"] == "ocr"


def test_scan_page():
    words = _paragraph_words(count=120, per_line=8)
    item = {"format": "jpg", "width": 1700, "height": 2200, "bytes": 400_000, "words": words, "ocr_done": True}
    feats = {"colours": 300, "background": 0.7, "white": 0.8, "edges": 0.05, "saturation": 3, "flat_share": 0.8}
    got = imgtriage.decide(item, DEFAULT, feats)
    assert (got["kind"], got["action"]) == ("scan", "ocr")
    assert imgtriage.decide(item, {**DEFAULT, "scan": True}, feats)["action"] == "model"
    assert imgtriage.kind_of(item, {**feats, "white": 0.3})[0] != "scan"


def test_screenshot_feats():
    words = [{"t": t, "x": 40 + i * 90, "y": 30, "w": 60, "h": 14}
             for i, t in enumerate(["File", "Edit", "View", "Help", "Search", "Save"])]
    item = {"format": "png", "width": 1280, "height": 800, "bytes": 80_000, "words": words, "ocr_done": True}
    feats = {"colours": 120, "background": 0.6, "white": 0.6, "edges": 0.04, "saturation": 12, "flat_share": 0.9}
    got = imgtriage.decide(item, DEFAULT, feats)
    assert (got["kind"], got["action"]) == ("screenshot", "ocr")
    assert imgtriage.decide(item, {**DEFAULT, "screenshot": True}, feats)["action"] == "model"
    assert imgtriage.action_of("screenshot", DEFAULT, {"words": []}) == "skip"
    assert imgtriage.kind_of(item)[0] == "structure"  # without pixels it is not called a screenshot


def test_caption_class_timing_is_structure():
    item = {"format": "png", "width": 800, "height": 400, "bytes": 40_000, "class": "timing",
            "words": _paragraph_words(), "ocr_done": True}
    assert imgtriage.kind_of(item) == ("structure", "설명이 구조 그림이라 함")


def test_none_safe_and_actions():
    assert imgtriage.kind_of({})[0] == "structure"
    assert imgtriage.kind_of(None)[0] == "structure"
    assert imgtriage.kind_of({"width": "x", "height": None, "words": "not json", "repeats": "?"})[0] == "structure"
    assert imgtriage.action_of("structure", {"structure": False}, None) == "skip"
    assert imgtriage.action_of("structure", {"structure": False}, {"text": "hello"}) == "ocr"
    assert imgtriage.action_of("text", {}) == "ocr"


# --- features -----------------------------------------------------------------------------------------------

def test_features_broken_bytes():
    assert imgtriage.features(b"not a picture", "png", 10, 10) is None
    assert imgtriage.features(imgtools.PNG_SIG + b"\x00" * 40, "png", 10, 10) is None
    assert imgtriage.features(None, "png", 10, 10) is None


def test_features_pure_path(monkeypatch):
    monkeypatch.setattr(imgtriage, "_pil", lambda: None)
    png, _ = picture([("HELLO WORLD", 10, 20)], width=320, height=120)
    feats = imgtriage.features(png, "png", 320, 120)
    assert feats["by"] == "png" and feats["white"] > 0.5 and feats["edges"] > 0
    assert imgtriage.features(b"\xff\xd8\xff" + b"\x00" * 100, "jpg", 100, 100) is None  # JPEG needs Pillow
    flat = imgtools.png_encode(100, 100, 1, b"\xff" * 10_000)
    assert imgtriage.features(flat, "png", 100, 100) == {
        "colours": 1, "background": 1.0, "white": 1.0, "edges": 0.0, "saturation": 0.0, "flat_share": 1.0,
        "samples": 10_000, "by": "png"}


def test_features_pure_path_refuses_big_png(monkeypatch):
    monkeypatch.setattr(imgtriage, "_pil", lambda: None)
    big = imgtools.png_encode(400, 400, 1, b"\xff" * 160_000)
    assert imgtriage.features(big, "png", 400, 400, budget_pixels=10_000) is None
    assert imgtriage.features(big, "png", None, None, budget_pixels=10_000) is None
    small = imgtriage.features(big, "png", 400, 400, budget_pixels=40_000)
    assert small and small["samples"] <= 40_000


@needs_pil
def test_features_with_pillow_drawings():
    rng = random.Random(1)
    photo = Image.new("RGB", (400, 300))
    photo.putdata([(min(255, x // 2 + rng.randrange(60)), min(255, y + rng.randrange(60)), rng.randrange(256))
                   for y in range(300) for x in range(400)])
    out = io.BytesIO()
    photo.save(out, "JPEG", quality=90)
    feats = imgtriage.features(out.getvalue(), "jpg", 400, 300)
    assert feats["by"] == "pil" and feats["colours"] > 2000 and feats["background"] < 0.25
    assert imgtriage.kind_of({"format": "jpg", "width": 400, "height": 300, "bytes": 40_000, "ocr_done": True},
                             feats)[0] == "photo"

    screen = Image.new("RGB", (1000, 700), (245, 245, 245))
    draw = ImageDraw.Draw(screen)
    draw.rectangle((0, 0, 1000, 40), fill=(40, 90, 160))
    draw.rectangle((0, 40, 200, 700), fill=(225, 228, 232))
    for i in range(6):
        draw.rectangle((240, 80 + i * 60, 900, 120 + i * 60), outline=(180, 180, 180), fill=(255, 255, 255))
        draw.text((250, 90 + i * 60), f"Field {i}: value", fill=(20, 20, 20))
    out = io.BytesIO()
    screen.save(out, "PNG")
    feats = imgtriage.features(out.getvalue(), "png", 1000, 700)
    words = [{"t": f"Field{i}", "x": 250, "y": 90 + i * 60, "w": 50, "h": 11} for i in range(6)]
    item = {"format": "png", "width": 1000, "height": 700, "bytes": len(out.getvalue()), "words": words,
            "ocr_done": True}
    assert imgtriage.kind_of(item, feats)[0] == "screenshot"

    icon = Image.new("RGB", (16, 16), (255, 255, 255))
    ImageDraw.Draw(icon).ellipse((2, 2, 13, 13), fill=(200, 0, 0))
    out = io.BytesIO()
    icon.save(out, "PNG")
    feats = imgtriage.features(out.getvalue(), "png", 16, 16)
    assert imgtriage.kind_of({"format": "png", "width": 16, "height": 16, "bytes": len(out.getvalue())},
                             feats)[0] == "decoration"


@needs_pil
def test_block_diagram_is_structure():
    diagram = Image.new("RGB", (800, 500), (255, 255, 255))
    draw = ImageDraw.Draw(diagram)
    boxes = [(50, 50), (330, 50), (610, 50), (330, 300)]
    for x, y in boxes:
        draw.rectangle((x, y, x + 140, y + 70), outline=(0, 0, 0), width=2)
    draw.line((190, 85, 330, 85), fill=(0, 0, 0), width=2)
    draw.line((470, 85, 610, 85), fill=(0, 0, 0), width=2)
    draw.line((400, 120, 400, 300), fill=(0, 0, 0), width=2)
    out = io.BytesIO()
    diagram.save(out, "PNG")
    feats = imgtriage.features(out.getvalue(), "png", 800, 500)
    words = [{"t": t, "x": x + 20, "y": y + 25, "w": 60, "h": 14}
             for t, (x, y) in zip(["CPU", "Memory", "Bus", "DMA"], boxes)]
    item = {"format": "png", "width": 800, "height": 500, "bytes": len(out.getvalue()), "words": words,
            "ocr_done": True}
    got = imgtriage.decide(item, DEFAULT, feats)
    assert (got["kind"], got["action"]) == ("structure", "model")


# --- speed --------------------------------------------------------------------------------------------------

def test_decide_is_fast_without_features():
    words = _paragraph_words()
    items = [{"format": ("png", "jpg", "emf")[i % 3], "width": 300 + i, "height": 200 + i % 50, "bytes": 30_000,
              "words": words if i % 2 else [], "ocr_done": bool(i % 4), "repeats": i % 4} for i in range(1000)]
    start = time.perf_counter()
    for item in items:
        imgtriage.decide(item, DEFAULT)
    assert time.perf_counter() - start < 2.0  # room for a slow CI runner
