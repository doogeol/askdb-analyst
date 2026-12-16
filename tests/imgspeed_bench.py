"""Where the time of 그림 읽기 goes, before and after (release notes 0.8.7). Not a test: run it by hand.

    python tests/imgspeed_bench.py [--latency 5] [--startup 3] [--scale 0.01] [--n 300] [--out DIR]

1. Real timings on this PC: preparing a picture (decode, shrink, encode) the old way (longer side 1568, PNG)
   and the new way (1024, JPEG for photos, nothing for a small one), the prompt's size, parsing and checking
   an answer, writing the cache file, and the start of the tool server every CLI request starts.
2. A simulated project of `--n` pictures (tests/imgmix) read by a fake model whose every request takes
   `--latency` seconds (+0.6 s per extra picture of a batch) after `--startup` seconds of process start (a CLI;
   0 for the direct connection). Time runs `--scale` times faster; the numbers are scaled back.
The real model's own time is not measured here: it is what `--latency` stands for.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from askdb import imgjob, imgread, imgtools, imgtriage  # noqa: E402
from tests import imgmix  # noqa: E402

OLD_COMMIT = "3d7a9a3"  # the last commit before imgspeed


def old_imgread():
    """askdb/imgread.py as it was before (its prompt and its sendable), loaded from git."""
    source = subprocess.run(["git", "-C", str(ROOT), "show", f"{OLD_COMMIT}:askdb/imgread.py"], capture_output=True,
                            text=True, encoding="utf-8", check=True).stdout
    module = types.ModuleType("askdb._imgread_old")
    module.__package__ = "askdb"
    sys.modules[module.__name__] = module
    exec(compile(source, "imgread_old.py", "exec"), module.__dict__)
    return module


def ms(fn, repeat=3):
    best, out = None, None
    for _ in range(repeat):
        begun = time.perf_counter()
        out = fn()
        took = (time.perf_counter() - begun) * 1000
        best = took if best is None else min(best, took)
    return best, out


def prep_table(old) -> list[str]:
    fixtures = {"도표 PNG 3000×2000": (imgmix._noise_png(3000, 2000, 1), "png"),
                "사진 JPEG 3000×2000": (imgmix.photo_jpeg(3000, 2000, 1), "jpg"),
                "화면 PNG 1400×900": (imgmix._noise_png(1400, 900, 2), "png"),
                "작은 PNG 600×400": (imgmix._noise_png(600, 400, 3), "png")}
    rows = ["| 그림 | 원본 | 예전: 준비 시간 · 보낸 바이트(base64) · 화소 | 지금: 준비 시간 · 보낸 바이트 · 화소 | 화소 배수 |",
            "|---|---:|---:|---:|---:|"]
    for name, (data, fmt) in fixtures.items():
        if data is None:
            continue
        t_old, s_old = ms(lambda: old.sendable(data, fmt))
        t_new, s_new = ms(lambda: imgread.sendable(data, fmt))
        b_old = len(base64.b64encode(s_old.data)) if s_old else 0
        b_new = len(base64.b64encode(s_new.data)) if s_new else 0
        def px(sent):
            got = imgtools.sniff(sent.data) if sent else None
            return (got.width * got.height, f"{got.width}×{got.height}") if got else (0, "보낼 수 없음")
        (n_old, d_old), (n_new, d_new) = px(s_old), px(s_new)
        rows.append(f"| {name} | {len(data) / 1000:,.0f} KB | {t_old:,.0f} ms · {b_old / 1000:,.0f} KB · {d_old} | "
                    f"{t_new:,.0f} ms · {b_new / 1000:,.0f} KB · {d_new} {s_new.ext} | "
                    + (f"{n_old / n_new:.1f}× |" if n_old and n_new else "예전엔 못 보냄 |"))
    return rows


def other_table(old, tmp: Path) -> list[str]:
    context = {"caption": "Figure 3-5 Reset timing", "where": "spec.pdf · 12쪽", "around": "본문 " * 400,
               "words": [{"t": f"SIG{i}", "x": i * 7, "y": i * 3, "w": 30, "h": 12} for i in range(300)]}
    p_old, p_new = old.prompt(context), imgread.prompt(context, kind="structure")
    p_batch = imgread.prompt_batch([(f"p{n}", context) for n in range(1, 5)], "structure")
    reply = "```json\n" + json.dumps(imgmix.BLOCK, ensure_ascii=False) + "\n```"
    sent = imgread.Sent("png", imgmix._noise_png(300, 200, 1))
    t_parse, _ = ms(lambda: [imgread.parse(reply) for _ in range(100)], 1)
    t_check, _ = ms(lambda: asyncio.run(imgread.read_one(imgmix.Vision(), sent, {"words": imgmix.BLOCK_WORDS}, model="m")), 3)
    from askdb.config import Project
    project = Project(tmp / "w")
    imgjob.folder(project).mkdir(parents=True, exist_ok=True)
    l2 = asyncio.run(imgread.read_one(imgmix.Vision(), sent, {"words": imgmix.BLOCK_WORDS}, model="m"))
    t_write, _ = ms(lambda: imgjob._write_cache(project, "a" * 64, {"l2": l2}), 5)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    t_mcp, _ = ms(lambda: subprocess.run([sys.executable, "-c", "import askdb.mcp_server"], env=env, check=True), 3)
    return ["| 단계 | 예전 | 지금 |", "|---|---:|---:|",
            f"| 프롬프트 (글자 300개·주변 글이 있는 그림 1장) | {len(p_old):,}자 | {len(p_new):,}자 |",
            f"| 프롬프트 (그림 4장 묶음, 1장당) | - | {len(p_batch) // 4:,}자 |",
            f"| 답 JSON 해석 1번 | {t_parse * 10:.0f} µs | 같음 |",
            f"| 답 해석+확인 (가짜 모델, 지연 0) | - | {t_check:.1f} ms |",
            f"| 캐시 파일 쓰기 1번 | - | {t_write:.1f} ms |",
            f"| CLI 요청마다 시작되는 도구 서버의 import (이 Mac) | {t_mcp:,.0f} ms | 직접 연결은 0 |"]


async def simulate(n: int, latency: float, startup: float, scale: float, tmp: Path, mode: str) -> dict:
    os.environ["ASKDB_CONFIG_DIR"] = str(tmp / mode / "cfg")  # no reading of another run is reused
    project, listed, _ = imgmix.project_with(tmp / mode, n, name=mode)
    imgjob.uses = lambda p: listed
    imgjob.context_of = lambda p, use: ({"caption": "", "where": use["path"], "words": imgjob._words_of(use)}, [])
    imgjob.plan(project, budget=120)
    imgjob.plan(project, budget=120)
    real_action = imgtriage.action_of
    if mode.startswith("old"):  # before: every picture but the store's tiny ones went to the model, 2 at a time
        imgjob.tune(project, parallel=2, batch=False, reuse=False)
        imgtriage.action_of = lambda kind, policy, item=None: (
            "skip" if kind == "decoration" and min((item or {}).get("width") or 99, (item or {}).get("height") or 99) < 48
            else "model")
    if mode.endswith("nobatch"):
        imgjob.tune(project, batch=False)
    fake = imgmix.Vision(latency=latency * scale, per_extra=0.6 * scale, startup=startup * scale,
                         serial=mode.endswith("serial"))

    async def call(prompt, sent):
        return await fake(prompt, sent)
    call.batch_most = 6 if startup and not mode.startswith("old") else imgjob.BATCH
    try:
        counts = imgjob.plan(project, budget=0)["counts"]
        imgjob.JOBS[imgjob.key_of(project.root)] = {"state": "running", "done": 0, "total": 0, "failed": 0}
        begun = time.monotonic()
        await imgjob.run(project, call, "corp/vision", endpoint=lambda: "E")
        took = (time.monotonic() - begun) / scale
    finally:
        imgtriage.action_of = real_action
    state = imgjob.state(project)
    return {"mode": mode, "candidates": counts["triage"]["candidates"], "model": state["done"],
            "requests": len(fake.calls), "minutes": took / 60, "per_minute": state["done"] / (took / 60),
            "useful_per_minute": counts["triage"]["candidates"] / (took / 60)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--latency", type=float, default=5.0)
    parser.add_argument("--startup", type=float, default=3.0)
    parser.add_argument("--scale", type=float, default=0.01)
    parser.add_argument("--n", type=int, default=300)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    tmp = Path(args.out or tempfile.mkdtemp(prefix="imgspeed-"))
    os.environ.setdefault("ASKDB_CONFIG_DIR", str(tmp / "cfg"))
    old = old_imgread()
    print("## 1. 이 PC에서 잰 준비 시간\n")
    print("\n".join(prep_table(old)) + "\n")
    print("\n".join(other_table(old, tmp)) + "\n")
    print(f"## 2. 가짜 모델로 {args.n}장 프로젝트 (요청 1번 {args.latency:g}초, 묶음의 그림 1장마다 +0.6초)\n")
    print("| 방식 | 모델에 보낸 그림 | 요청 수 | 걸린 시간 | 모델 그림/분 | 프로젝트 전체 그림/분 |")
    print("|---|---:|---:|---:|---:|---:|")
    labels = {"old-cli": f"예전 · CLI (요청마다 시작 {args.startup:g}초, 2건씩)",
              "new-cli": f"지금 · CLI (시작 {args.startup:g}초, 4건씩, 작은 그림 6장 묶음)",
              "old-direct": "예전 · 직접 연결 (OpenCode 시작 0초로 가정, 2건씩)",
              "new-direct": "지금 · 직접 연결 HTTP (4건씩, 작은 그림 4장 묶음)",
              "new-direct-nobatch": "지금 · 직접 연결 HTTP, 묶음 끔",
              "old-direct-serial": "예전 · 서버가 한 번에 1건만 답할 때",
              "new-direct-serial": "지금 · 서버가 한 번에 1건만 답할 때"}
    for mode in labels:
        startup = args.startup if mode.endswith("cli") else 0.0
        got = asyncio.run(simulate(args.n, args.latency, startup, args.scale, tmp, mode))
        label = labels[mode]
        print(f"| {label} | {got['model']} / {got['candidates']} | {got['requests']} | {got['minutes']:.1f}분 | "
              f"{got['per_minute']:.1f} | {got['useful_per_minute']:.1f} |")


if __name__ == "__main__":
    main()
