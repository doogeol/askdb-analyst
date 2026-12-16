"""Triage before the picture-reading model: which pictures the model must read, which OCR words are enough
for, and which are skipped. Everything here is cheap: a dict of what is already known (size, OCR words, the
caption's class, repeats) and, when it can be had, a few pixel statistics on a small sampled grid."""
from __future__ import annotations

import io
import json
import re
from collections import Counter

from . import imgtools

TRIAGE_REV = "1"
KINDS = ("structure", "screenshot", "photo", "scan", "text", "decoration")
KIND_WORDS = {"structure": "도표·차트·다이어그램·표", "screenshot": "화면 캡처", "photo": "사진", "scan": "스캔 문서",
              "text": "글자 위주 그림", "decoration": "장식·아이콘"}
POLICY_KEYS = ("structure", "screenshot", "photo", "scan")  # 설정 › 그림 읽기 '무엇을 모델에게 읽힐까요'
POLICY_DEFAULT = {"structure": True, "screenshot": False, "photo": False, "scan": False}

STRUCTURE_CLASSES = ("block", "flow", "timing", "schematic", "table", "chart")
RASTER = ("png", "jpg", "gif", "webp", "bmp", "tiff")
MAX_PIL_PIXELS = 100_000_000  # never hand Pillow a picture larger than this (by its header)


def policy_of(raw) -> dict:
    """The four toggles as booleans; a missing or non-boolean value takes its default."""
    raw = raw if isinstance(raw, dict) else {}
    return {key: raw[key] if isinstance(raw.get(key), bool) else POLICY_DEFAULT[key] for key in POLICY_KEYS}


# --- pixel statistics ---------------------------------------------------------------------------------------

def _pil():
    """The PIL.Image module, or None when Pillow is not installed (the shipped app has none)."""
    try:
        from PIL import Image
        return Image
    except Exception:
        return None


def features(data: bytes | None, fmt: str | None, width: int | None, height: int | None, *,
             budget_pixels: int = 400_000) -> dict | None:
    """Cheap pixel statistics on a sampled grid of at most about `budget_pixels` pixels, or None when the
    picture cannot be decoded cheaply. Pillow decodes any raster format when it is there; without it only a
    PNG of at most 4 x budget_pixels pixels is decoded (pure Python is slow). Never raises."""
    try:
        if not data or budget_pixels <= 0:
            return None
        got = _decode_pil(data, budget_pixels)
        if got:
            return _stats(*got, by="pil")
        if (fmt or "").lower() != "png":
            return None
        if not (width and height):
            known = imgtools.sniff(data)
            width, height = (known.width, known.height) if known else (None, None)
        if not (width and height) or width * height > budget_pixels * 4:
            return None
        got = imgtools.png_decode(data)
        if not got:
            return None
        w, h, channels, pixels = got
        step = max(1, int(((w * h) / budget_pixels) ** 0.5 + 0.999))
        return _stats(w, h, channels, pixels, step, by="png")
    except Exception:
        return None


def _decode_pil(data: bytes, budget: int):
    image_mod = _pil()
    if image_mod is None:
        return None
    try:
        image = image_mod.open(io.BytesIO(data))
        w, h = image.size
        if not w or not h or w * h > MAX_PIL_PIXELS:
            return None
        if w * h > budget:
            factor = (w * h / budget) ** 0.5
            image.draft("RGB", (max(1, int(w / factor)), max(1, int(h / factor))))  # JPEG: decode smaller
        image = image.convert("RGB")
        w, h = image.size
        if w * h > budget:
            factor = (w * h / budget) ** 0.5
            image = image.resize((max(1, int(w / factor)), max(1, int(h / factor))), image_mod.NEAREST)
            w, h = image.size
        return w, h, 3, image.tobytes(), 1
    except Exception:
        return None


def _stats(width: int, height: int, channels: int, pixels: bytes, step: int, *, by: str) -> dict | None:
    """Colours (5 bits a channel), background share, near-white share, edge density, saturation, and the
    share of the top 8 colours, over every `step`-th pixel of every `step`-th row."""
    stride = width * channels
    xs = range(0, width, step)
    colours: Counter = Counter()
    white = sat = edges = pairs = total = 0
    above = None
    for y in range(0, height, step):
        row = pixels[y * stride:(y + 1) * stride]
        grays = []
        for x in xs:
            at = x * channels
            if channels >= 3:
                r, g, b = row[at], row[at + 1], row[at + 2]
                if channels == 4 and row[at + 3] < 16:
                    r = g = b = 255  # a transparent pixel shows the page
            else:
                r = g = b = row[at]
                if channels == 2 and row[at + 1] < 16:
                    r = g = b = 255
            colours[((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)] += 1
            low, high = min(r, g, b), max(r, g, b)
            white += low >= 230
            sat += high - low
            grays.append((299 * r + 587 * g + 114 * b) // 1000)
        for i in range(1, len(grays)):
            edges += abs(grays[i] - grays[i - 1]) > 32
        pairs += len(grays) - 1
        if above is not None:
            for i in range(len(grays)):
                edges += abs(grays[i] - above[i]) > 32
            pairs += len(grays)
        above = grays
        total += len(grays)
    if not total:
        return None
    top = colours.most_common(8)
    return {"colours": len(colours), "background": round(top[0][1] / total, 3),
            "white": round(white / total, 3), "edges": round(edges / max(pairs, 1), 3),
            "saturation": round(sat / total, 1), "flat_share": round(sum(n for _, n in top) / total, 3),
            "samples": total, "by": by}


# --- words ----------------------------------------------------------------------------------------------------

_CLEAN_NUMBER = re.compile(r"[+\-]?\d+(?:[.,:/\-]\d+)*%?")
_CLEAN_WORD = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣_\-.'/&]*")
_EDGE_PUNCT = "\"'()[]{}<>.,;:!?·…“”‘’"


def _words(item: dict) -> list[dict]:
    raw = item.get("words")
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out = []
    for word in raw:
        if isinstance(word, dict) and isinstance(word.get("t"), str):
            try:
                out.append({"t": word["t"], "x": float(word.get("x") or 0), "y": float(word.get("y") or 0),
                            "w": float(word.get("w") or 0), "h": float(word.get("h") or 0)})
            except (TypeError, ValueError):
                continue
    return out


def _clean(token: str) -> bool:
    token = token.strip(_EDGE_PUNCT)
    if not token:
        return False
    if _CLEAN_NUMBER.fullmatch(token):
        return True
    return len(token) >= 2 and bool(_CLEAN_WORD.fullmatch(token))


def _lines(words: list[dict]) -> list[list[dict]]:
    """Words grouped into rows by the middle of their boxes, each row sorted left to right."""
    heights = sorted(w["h"] for w in words if w["h"] > 0)
    tol = max((heights[len(heights) // 2] if heights else 10) * 0.5, 2)
    lines: list[list[dict]] = []
    middle = None
    for word in sorted(words, key=lambda w: w["y"] + w["h"] / 2):
        mid = word["y"] + word["h"] / 2
        if lines and abs(mid - middle) <= tol:
            lines[-1].append(word)
        else:
            lines.append([word])
            middle = mid
    return [sorted(line, key=lambda w: w["x"]) for line in lines]


def _clusters(values: list[float], tol: float) -> list[list[float]]:
    """Sorted values in groups no wider than 2 x tol (so a row of words never chains into one group)."""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][0] <= 2 * tol:
            groups[-1].append(value)
        else:
            groups.append([value])
    return groups


def _tol(words: list[dict]) -> float:
    heights = sorted(w["h"] for w in words if w["h"] > 0)
    return max(heights[len(heights) // 2] * 0.6 if heights else 6, 4)


def _cells(line: list[dict], gap: float) -> list[float]:
    """Where the cells of a row begin: the first word, and every word after a gap wider than `gap` (words of
    running text are one space apart, the cells of a table much further)."""
    starts, end = [], None
    for word in line:
        if end is None or word["x"] - end > gap:
            starts.append(word["x"])
        end = max(end or 0, word["x"] + word["w"])
    return starts


def _table_like(words: list[dict], lines: list[list[dict]] | None = None) -> bool:
    """At least 3 column positions, each starting a cell (a word after a wide gap) in at least 3 rows and in
    half of the rows that hold 3 or more cells: the words sit in a grid."""
    if len(words) < 9:
        return False
    lines = lines if lines is not None else _lines(words)
    heights = sorted(w["h"] for w in words if w["h"] > 0)
    gap = max(heights[len(heights) // 2] * 1.5 if heights else 15, 8)
    rows = [cells for cells in (_cells(line, gap) for line in lines) if len(cells) >= 3]
    if len(rows) < 3:
        return False
    tol = _tol(words)
    starts = [(x, i) for i, cells in enumerate(rows) for x in cells]
    columns = 0
    for group in _clusters([x for x, _ in starts], tol):
        lo, hi = group[0], group[-1]
        hit = {i for x, i in starts if lo <= x <= hi}
        if len(hit) >= max(3, len(rows) * 0.5):
            columns += 1
    return columns >= 3


def _paragraphs(words: list[dict], lines: list[list[dict]]) -> bool:
    """Rows that begin at one or two left margins (80% of the rows): running text, not scattered labels."""
    if len(lines) < 3:
        return False
    groups = sorted((len(g) for g in _clusters([line[0]["x"] for line in lines], _tol(words) * 1.5)),
                    reverse=True)
    return sum(groups[:2]) >= 0.8 * len(lines)


# --- kinds and actions ----------------------------------------------------------------------------------------

def kind_of(item: dict, feats: dict | None = None) -> tuple[str, str]:
    """(kind, a short Korean reason). Rules, first match wins; when unsure the kind is "structure", which
    the model reads (the behaviour before triage):
    1. decoration: the caption class says so; a raster picture with a side under 48 or under 2048 bytes;
       wider than 8:1 with the short side under 120 (rules, bullets, banners); the same picture in 3 or more
       documents (a logo); or at most 3 colours and the long side under 200.
    2. the caption class: block/flow/timing/schematic/table/chart -> structure; photo, screenshot, scan.
    3. photo: OCR known to have found at most 3 words, and many colours (over 2000) on a small background
       (under 25%); without pixels, a JPEG in which OCR found nothing.
    4. scan: long side 1400 or more, aspect 1.2 to 1.6, 80 words or more, mostly white (60%) when known.
    5. words in a grid (3 columns over 3 rows) -> structure.
    6. text: 40 words or more, 85% of them clean, rows at one or two left margins.
    7. screenshot: top 8 colours cover 70%, 4 to 2000 colours, background 30% or more, 5 words or more.
    8. everything else -> structure."""
    item = item if isinstance(item, dict) else {}
    fmt = str(item.get("format") or "").lower()
    w, h = _int(item.get("width")), _int(item.get("height"))
    size = _int(item.get("bytes"))
    cls = item.get("class")
    lo, hi = (min(w, h), max(w, h)) if w and h else (None, None)

    if cls == "decoration":
        return "decoration", "설명에 장식으로 적힘"
    if lo is not None and lo < 48 and fmt in RASTER + ("",):
        return "decoration", "작은 그림(아이콘·장식)"
    if size is not None and size < 2048 and fmt in RASTER:
        return "decoration", "작은 그림(아이콘·장식)"
    if lo is not None and hi / max(lo, 1) > 8 and lo < 120:
        return "decoration", "가늘고 긴 그림(선·띠)"
    repeats = _int(item.get("repeats"))
    if repeats is not None and repeats >= 3:
        return "decoration", f"{repeats}개 문서에 되풀이(로고)"
    if feats and feats.get("colours", 99) <= 3 and hi is not None and hi < 200:
        return "decoration", "색이 거의 없는 작은 그림"

    if cls in STRUCTURE_CLASSES:
        return "structure", "설명이 구조 그림이라 함"
    if cls == "photo":
        return "photo", "설명이 사진이라 함"
    if cls == "screenshot":
        return "screenshot", "설명이 화면 캡처라 함"
    if cls == "scan":
        return "scan", "설명이 스캔 쪽이라 함"

    words = _words(item)
    count = len(words) or len(str(item.get("text") or "").split())
    ocr_known = bool(item.get("ocr_done")) or count > 0

    if ocr_known and count <= 3:
        if feats and feats.get("colours", 0) > 2000 and feats.get("background", 1) < 0.25:
            return "photo", "글자 없는 사진" if not count else "글자가 거의 없는 사진"
        if not feats and fmt == "jpg" and count == 0:
            return "photo", "글자 없는 사진"

    if (hi is not None and hi >= 1400 and 1.2 <= hi / max(lo, 1) <= 1.6 and count >= 80
            and (not feats or feats.get("white", 0) >= 0.6)):
        return "scan", "스캔한 문서 쪽"

    lines = _lines(words) if words else []
    table = _table_like(words, lines) if words else False
    if table:
        return "structure", "표처럼 칸이 맞춰진 글자"

    if len(words) >= 40 and sum(_clean(w["t"]) for w in words) >= 0.85 * len(words) and _paragraphs(words, lines):
        return "text", "글자가 많고 깨끗함(OCR로 충분)"

    if (feats and count >= 5 and feats.get("flat_share", 0) >= 0.7 and 4 <= feats.get("colours", 0) <= 2000
            and feats.get("background", 0) >= 0.3):
        return "screenshot", "화면 캡처"

    return "structure", "구조를 읽어야 하는 그림"


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _has_words(item: dict | None) -> bool:
    if not isinstance(item, dict):
        return False
    return bool(_words(item)) or bool(str(item.get("text") or "").strip())


def action_of(kind: str, policy: dict, item: dict | None = None) -> str:
    """"model", "ocr" or "skip" for a kind under the toggles. A kind the model does not read keeps its OCR
    words when it has any."""
    policy = policy_of(policy)
    if kind == "decoration":
        return "skip"
    if kind == "text":
        return "ocr"
    if kind == "photo":
        return "model" if policy["photo"] else "skip"
    if kind == "scan":
        return "model" if policy["scan"] else "ocr"
    if kind == "screenshot":
        return "model" if policy["screenshot"] else ("ocr" if _has_words(item) else "skip")
    return "model" if policy["structure"] else ("ocr" if _has_words(item) else "skip")


def decide(item: dict, policy: dict, feats: dict | None = None) -> dict:
    """{"kind", "action", "why", "rev"} for one picture."""
    kind, why = kind_of(item, feats)
    return {"kind": kind, "action": action_of(kind, policy, item), "why": why, "rev": TRIAGE_REV}
