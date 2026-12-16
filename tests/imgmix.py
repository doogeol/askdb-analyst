"""A mixed set of document pictures for the speed tests and the benchmark (tests/imgspeed_bench.py): icons and a
logo repeated across documents, photos without words, text screenshots whose OCR words are rich and clean,
scanned pages, and diagrams/tables that need a model. Pictures are made with Pillow when it is there, else
with the hand-written PNG encoder (askdb.imgtools.png_encode); no warehouse: `uses` is what a sync lists.
A fake model (`Vision`) answers single and batch prompts with a known reading per picture, after a set
latency, and can fail in named ways."""
from __future__ import annotations

import asyncio
import functools
import hashlib
import io
import json
import random
import re

from askdb import imgjob, imgtools

try:
    from PIL import Image, ImageDraw
except Exception:  # noqa: BLE001
    Image = ImageDraw = None

BLOCK = {"class": "block", "description": "제어기와 메모리가 버스로 이어진 블록도입니다.", "text": "CTRL MEM BUS",
         "labels": ["CTRL", "MEM"], "structured": {"components": [{"id": "c1", "name": "CTRL", "kind": "unit"},
                                                                  {"id": "c2", "name": "MEM", "kind": "unit"}],
                                                   "connections": [{"from": "c1", "to": "c2", "label": "BUS", "dir": "one"}]}}
BLOCK_WORDS = [{"t": t, "x": 20 + 60 * i, "y": 30, "w": 40, "h": 12} for i, t in enumerate(["CTRL", "MEM", "BUS"])]


@functools.lru_cache(maxsize=2048)
def _noise_png(width: int, height: int, seed: int) -> bytes:
    rng = random.Random(seed)
    if Image is not None:
        im = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(im)
        for _ in range(12):
            x, y = rng.randrange(max(width - 60, 1)), rng.randrange(max(height - 30, 1))
            draw.rectangle([x, y, x + 50, y + 24], outline="black", width=2)
            draw.line([x, y, rng.randrange(width), rng.randrange(height)], fill=(0, 0, 200), width=2)
        draw.text((5, 5), f"FIG {seed}", fill="black")
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()
    pixels = bytes(rng.randrange(200, 256) for _ in range(width * height))
    return imgtools.png_encode(width, height, 1, pixels)


@functools.lru_cache(maxsize=512)
def photo_jpeg(width: int, height: int, seed: int) -> bytes | None:
    if Image is None:
        return None
    im = Image.effect_noise((width, height), 60).convert("RGB")
    im = Image.merge("RGB", [band.point(lambda v, k=k: (v + seed * 7 * k) % 256) for k, band in enumerate(im.split())])
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()


def _text_words(n: int = 60) -> list[dict]:
    words, x, y = [], 10, 10
    for i in range(n):
        word = ["register", "value", "reset", "clock", "enable", "status", "mode", "control"][i % 8]
        words.append({"t": word, "x": x, "y": y, "w": 9 * len(word), "h": 14})
        x += 9 * len(word) + 8
        if x > 600:
            x, y = 10, y + 22
    return words


def _scan_words(n: int = 120) -> list[dict]:
    return [{**w, "x": w["x"] + 40, "y": w["y"] * 2 + 60} for w in _text_words(n)]


def project_with(tmp_path, n: int = 300, mix: dict | None = None, name: str = "p", seed: int = 0):
    """(project, uses, kinds by sha): `n` pictures of n // 10 documents, agreed (all documents). `mix` is the
    share of each sort; by default about a quarter need a model."""
    from askdb.config import Project

    mix = mix or {"icon": 0.06, "logo": 0.04, "photo": 0.2, "text": 0.36, "scan": 0.06, "diagram": 0.28}
    project = Project(tmp_path / name)
    folder = imgjob.folder(project)
    folder.mkdir(parents=True, exist_ok=True)
    sorts = [s for s, share in mix.items() for _ in range(round(share * n))][:n]
    sorts += ["diagram"] * (n - len(sorts))
    random.Random(seed).shuffle(sorts)
    logo = _noise_png(160, 120, 999)
    listed, truth = [], {}
    for k, sort in enumerate(sorts):
        doc = f"spec-{k // 10:02d}.pdf"
        words: list = []
        fmt, status = "png", "ocr"
        if sort == "icon":
            data = _noise_png(24, 24, k)
        elif sort == "logo":
            data = logo
        elif sort == "photo":
            data, fmt = photo_jpeg(640, 480, k + seed) or _noise_png(640, 480, k), "jpg"
            fmt = "jpg" if data[:2] == b"\xff\xd8" else "png"
        elif sort == "text":
            data, words = _noise_png(700, 300, k + seed * 1000), _text_words()
        elif sort == "scan":
            data, words = _noise_png(1700, 2200, k + seed * 1000) if Image else _noise_png(400, 520, k), _scan_words()
        else:
            data, words = _noise_png(600, 400, k + seed * 1000), list(BLOCK_WORDS)
        sha = hashlib.sha256(data).hexdigest()
        found = imgtools.sniff(data)
        width, height = (found.width, found.height) if found else (None, None)
        if sort == "scan" and Image is None:
            width, height = 1700, 2200  # the sizes the rule looks at
        (folder / f"{sha}.{fmt}").write_bytes(data)
        listed.append({"sha": sha, "format": fmt, "file": f"{sha}.{fmt}", "class": None, "words": json.dumps(words),
                       "source": "docs", "path": doc, "page": k % 10 + 1, "label": None, "caption": None,
                       "labels": None, "section_id": None, "status": status, "width": width, "height": height,
                       "bytes": len(data)})
        truth[sha] = sort
    imgjob.agree(project, "OpenCode · corp/vision", all_docs=True, per_doc=300, endpoint="E")
    return project, listed, truth


def install(monkeypatch, projects: dict) -> None:
    """`imgjob.uses` and `context_of` for the projects {project root key: uses} (no warehouse)."""
    def uses(project):
        return projects[imgjob.key_of(project.root)]

    def context_of(project, use):
        return ({"caption": "", "where": use["path"], "words": imgjob._words_of(use)}, [])
    monkeypatch.setattr(imgjob, "uses", uses)
    monkeypatch.setattr(imgjob, "context_of", context_of)


class Vision:
    """A fake picture-reading connection: `await vision(prompt, sent)`; `sent` one picture or a list.

    latency: seconds per request; per_extra: seconds added per extra picture of a batch; startup: seconds of a
    process start per request (a CLI); serial: the server answers one request at a time. mode: honest | broken_batch (the batch answer is not JSON, singles are
    fine) | partial_batch (the batch answer leaves the last picture out) | no_ids (objects in order, no ids)."""

    def __init__(self, truth: dict = BLOCK, latency: float = 0.0, per_extra: float = 0.0, startup: float = 0.0,
                 mode: str = "honest", serial: bool = False):
        self.truth, self.latency, self.per_extra, self.startup, self.mode = truth, latency, per_extra, startup, mode
        self.serial = asyncio.Lock() if serial else None  # a server that answers one request at a time
        self.calls: list[tuple[str, int, int]] = []  # (prompt, pictures, bytes)
        self.active = self.most = 0

    async def __call__(self, prompt: str, sent) -> str:
        pictures = list(sent) if isinstance(sent, (list, tuple)) else [sent]
        self.calls.append((prompt, len(pictures), sum(len(p.data) for p in pictures)))
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            await asyncio.sleep(self.startup)
            if self.serial is not None:
                async with self.serial:
                    await asyncio.sleep(self.latency + self.per_extra * (len(pictures) - 1))
            else:
                await asyncio.sleep(self.latency + self.per_extra * (len(pictures) - 1))
        finally:
            self.active -= 1
        ids = re.findall(r"\[자료 (p\d+):", prompt)
        if not ids:
            return "```json\n" + json.dumps(self.truth, ensure_ascii=False) + "\n```"
        if self.mode == "broken_batch":
            return '{"pictures": [{"id": "p1", "class": "blo'
        items = [{"id": i, **self.truth} for i in ids]
        if self.mode == "partial_batch":
            items = items[:-1]
        if self.mode == "no_ids":
            items = [{k: v for k, v in x.items() if k != "id"} for x in items]
        return "<think>살펴보면 {중괄호}가 있다</think>" + json.dumps({"pictures": items}, ensure_ascii=False)
