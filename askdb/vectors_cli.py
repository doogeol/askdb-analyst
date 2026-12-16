"""`askdb embed ...`: AI 검색 색인(의미 검색) from the command line, with the screen's words.

    askdb embed status   <project> [--json]          상태
    askdb embed update   <project> [--json]          업데이트 (새로 생기거나 바뀐 조각만; 별칭 index, refresh)
    askdb embed rebuild  <project> [--json] [--yes]  새로 만들기 (별칭 reindex)
    askdb embed verify   <project> [--json]          점검 (별칭 check)
    askdb embed selftest [<project>] [--json]        의미 검색 시험 (별칭 test)
    askdb embed benchmark [<project>] [--device cpu|gpu|auto] [--chunks N] [--json]
                                                     장치 시험: CPU와 그래픽 장치의 속도·일치도 (별칭 bench)

Exit codes (종료 코드):
    0    최신 · 성공 · 문제 없음
    1    실패 (오류)
    2    모델 없음 또는 의미 검색 꺼짐 · 새로 만들기를 확인하지 않음 (TTY 가 아닌데 --yes 없음, 또는 거절)
    3    상태가 최신 아님 (status) · 점검에서 문제 발견 (verify)
    130  중지됨 (Ctrl+C)

update and rebuild run the job in this process (the embedding itself in the `askdb embed-worker` child,
as the screen's do) until it ends, with the progress on stderr at most once a second.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

EPILOG = """종료 코드:
  0    최신 · 성공 · 문제 없음
  1    실패 (오류)
  2    모델 없음 또는 의미 검색 꺼짐 · 새로 만들기를 확인하지 않음 (--yes 없음)
  3    상태가 최신 아님 (status) · 점검에서 문제 발견 (verify)
  130  중지됨 (Ctrl+C)"""

OK, FAILED, NO_MODEL, NOT_LATEST, STOPPED = 0, 1, 2, 3, 130

MAKE_WORKER = None  # tests put an in-process embedder here; None: the shared child process
POLL = 0.1  # seconds between looks at the job
PROGRESS_EVERY = 1.0  # at most one progress line a second


def add_parser(sub) -> None:
    """The `embed` command and its actions, under `sub` (the subparsers of `askdb`)."""
    embed = sub.add_parser("embed", help="AI 검색 색인(의미 검색): 상태·업데이트·새로 만들기·점검·시험",
                           description="AI 검색 색인(의미 검색)", epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = embed.add_subparsers(dest="embed_given", required=True)
    for name, aliases, help_text in (
            ("status", [], "상태 보기"),
            ("update", ["index", "refresh"], "업데이트: 새로 생기거나 바뀐 조각만 색인 (끝날 때까지, Ctrl+C 로 중지)"),
            ("rebuild", ["reindex"], "새로 만들기: 모든 조각을 다시 색인 (완성될 때까지 지금 색인을 씀)"),
            ("verify", ["check"], "점검: 색인이 온전한지 확인"),
            ("selftest", ["test"], "의미 검색 시험: 고정된 문장으로 모델이 뜻을 찾는지 확인"),
            ("benchmark", ["bench"], "장치 시험: 시험 조각으로 CPU와 그래픽 장치의 속도와 결과 일치도를 비교")):
        p = actions.add_parser(name, aliases=aliases, help=help_text, epilog=EPILOG,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
        if name in ("selftest", "benchmark"):
            p.add_argument("project", nargs="?", default=None, help="프로젝트 폴더 (없어도 됨)")
        else:
            p.add_argument("project", help="프로젝트 폴더")
        p.add_argument("--json", action="store_true", help="JSON 으로 출력")
        if name == "rebuild":
            p.add_argument("--yes", action="store_true", help="확인 없이 새로 만들기")
        if name == "benchmark":
            p.add_argument("--device", choices=("cpu", "gpu", "auto"), default="auto",
                           help="cpu: CPU만 · gpu: 그래픽 장치만 (기준인 CPU도 함께 계산) · auto: 모두 (기본)")
            p.add_argument("--chunks", type=int, default=200, help="시험 조각 수 (기본 200, 최대 5000)")
        p.set_defaults(embed_action=name)


def command(args) -> int:
    """Runs `askdb embed <action>`; returns the exit code."""
    action = args.embed_action
    project = None if args.project is None else _project(args.project)
    if action == "status":
        return status_command(project, args.json)
    if action == "verify":
        return verify_command(project, args.project, args.json)
    if action == "selftest":
        return selftest_command(args.json)
    if action == "benchmark":
        return benchmark_command(args.device, args.chunks, args.json)
    if action == "rebuild":
        return run_command(project, args.project, args.json, rebuild=True, yes=args.yes)
    return run_command(project, args.project, args.json, rebuild=False)


def _project(given: str):
    from . import location
    from .config import Project

    project = Project(given)
    moved = location.tombstone(project.root.parent)
    if moved is not None:
        sys.exit(f"이 폴더는 {moved.get('to', '')} 로 옮겨졌습니다. 새 위치의 프로젝트를 지정하세요.")
    if not project.config_path.is_file():
        sys.exit(f"프로젝트가 아닙니다: {project.root}")
    return project


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


# --- status -------------------------------------------------------------------------------------

def status_code(shown: dict) -> int:
    phase = shown.get("phase")
    if phase == "latest":
        return OK
    if phase in ("missing", "off"):
        return NO_MODEL
    if phase == "failed":
        return FAILED
    return NOT_LATEST


def status_lines(shown: dict) -> list[str]:
    from . import location, vectors

    counts, model = shown["counts"], shown["model"]
    if model.get("present"):
        about = f"{model['id']}, 버전 {model['version']}, {model['dim']}차원, {model['licence']}"
    else:
        about = f"모델 파일 없음, {model['licence']}"
    lines = [shown["use"]["line"],
             f"상태: {shown['line']}",
             f"마지막 업데이트: {shown.get('updated_at') or '아직 없음'}",
             f"조각 {counts['chunks']:,} · 색인됨 {counts['indexed']:,} · 오래된 {counts['stale']:,} · 실패 {counts['failed']:,}",
             f"모델: {model['name']} ({about})",
             f"디스크: {location.size(int(shown.get('bytes') or 0))}",
             shown["usage"]["line"],
             f"자동 업데이트: {vectors.AUTO_WORDS.get(shown.get('auto'), shown.get('auto'))}"]
    device = shown.get("device")
    if device:
        lines += [f"{device['line']} · 설정: {device['setting_words']} · 스레드 {device['threads']}",
                  device["available_line"]]
        lines += [device[key] for key in ("rate_line", "memory_line", "parity_line", "switched_line") if device.get(key)]
        if device.get("index", {}).get("line"):
            lines.append(device["index"]["line"])
        if device.get("note"):
            lines.append(f"{device['note']} (설명: {device['docs']})")
    warning = shown.get("warning")
    if warning:
        text = warning.get("text") if isinstance(warning, dict) else str(warning)
        at = warning.get("at") if isinstance(warning, dict) else None
        lines.append(f"경고: {text}" + (f" ({at})" if at else ""))
    return lines


def status_command(project, as_json: bool) -> int:
    from . import vectors

    shown = vectors.status(project)
    if as_json:
        _print_json(shown)
    else:
        print("\n".join(status_lines(shown)))
    return status_code(shown)


# --- update · rebuild ---------------------------------------------------------------------------

def _interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _confirm_rebuild(project) -> bool:
    from . import vectors

    counts = vectors.status(project)["counts"]
    if counts["indexed"]:
        meanwhile = "새 색인이 완성될 때까지 지금 색인을 그대로 씁니다."
    else:
        meanwhile = "지금은 색인이 없어, 새 색인이 완성될 때까지 키워드(단어)로만 찾습니다."
    print(f"색인을 처음부터 새로 만듭니다 (조각 {counts['chunks']:,}개).\n{meanwhile}\n"
          "실패하거나 중지하면 아무것도 바뀌지 않습니다.", flush=True)
    try:
        answer = input("계속할까요? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in ("y", "yes", "예", "네", "ㅇ")


def _not_started(project) -> int:
    """Why the job did not start: the same words as the screen."""
    from . import vectors

    if vectors.model_key() is None:
        print("의미 검색: 사용 안 함 (모델 파일 없음)", file=sys.stderr)
        return NO_MODEL
    if not vectors.enabled():
        print("의미 검색: 사용 안 함 (설정에서 꺼짐)", file=sys.stderr)
        return NO_MODEL
    if not project.warehouse.is_file():
        print("색인할 자료가 없습니다. 먼저 동기화하세요.", file=sys.stderr)
        return FAILED
    print("색인을 시작하지 못했습니다.", file=sys.stderr)
    return FAILED


def progress_line(job) -> str:
    from . import vectors

    eta = job.eta()
    left = f" · {vectors._duration(eta)} 남음" if eta else " · 남은 시간 계산 중"
    what = "새로 만드는 중" if job.rebuild else "색인 중"
    if job.waiting:
        left += f" · 멈춤 ({job.waiting})"
    return f"{what} {job.done:,}/{job.total:,}{left}"


def _follow(job) -> None:
    """Until the job ends, a progress line on stderr when it changed, at most once a second."""
    said, last = None, 0.0
    while job.running():
        now = time.monotonic()
        if now - last >= PROGRESS_EVERY and job.total:
            line = progress_line(job)
            if line != said:
                print(line, file=sys.stderr, flush=True)
                said, last = line, now
        time.sleep(POLL)


def run_command(project, given: str, as_json: bool, rebuild: bool, yes: bool = False) -> int:
    from . import vectors

    if vectors.model_key() is None or not vectors.enabled():
        return _not_started(project)
    if rebuild and not yes:
        if not _interactive():
            print("새로 만들기는 확인이 필요합니다. 계속하려면 --yes 를 붙이세요: "
                  f"askdb embed rebuild {given} --yes", file=sys.stderr)
            return NO_MODEL
        if not _confirm_rebuild(project):
            print("새로 만들지 않았습니다. 색인은 그대로입니다.", file=sys.stderr)
            return NO_MODEL
    started = (vectors.rebuild(project, make_worker=MAKE_WORKER) if rebuild
               else vectors.start(project, auto=False, make_worker=MAKE_WORKER))
    job = vectors._jobs.get(str(project.root))
    if not started or job is None:
        return _not_started(project)
    try:
        try:
            _follow(job)
        except KeyboardInterrupt:
            try:
                vectors.stop(project)
                vectors.wait_idle(project, 15)
            except KeyboardInterrupt:
                pass
            print("중지했습니다. " + ("새로 만들던 것은 버리고 지금 색인을 그대로 씁니다." if rebuild
                                    else "만든 부분은 남습니다."), file=sys.stderr, flush=True)
            if as_json:
                _print_json({**vectors.status(project), "result": "stopped"})
            return STOPPED
    finally:
        vectors.close_service()
    shown = vectors.status(project)
    if as_json:
        _print_json({**shown, "result": job.state, "error": job.error})
    if job.state == "done":
        if not as_json:
            print(f"{'새로 만들었습니다' if rebuild else '업데이트했습니다'}. 상태: {shown['line']}")
        return OK
    if job.state == "stopped":
        if not as_json:
            print("중지됨. " + ("색인은 그대로입니다." if rebuild else "만든 부분은 남습니다."), file=sys.stderr)
        return STOPPED
    if not as_json:
        print(f"실패: {job.error or '알 수 없는 오류'}" +
              (" (새로 만들기는 반영되지 않았고, 색인은 그대로입니다.)" if rebuild else ""), file=sys.stderr)
    return FAILED


# --- verify · selftest --------------------------------------------------------------------------

def verify_command(project, given: str, as_json: bool) -> int:
    from . import vectors

    found = vectors.verify(project)
    if as_json:
        _print_json(found)
    else:
        print(found["line"])
        for item in found["problems"]:
            print(f"- {item['words']}")
        if found.get("fix"):
            print(f"고치려면: askdb embed {found['fix']} {given}")
    if found["ok"]:
        return OK
    if any(item["code"] == "no_model" for item in found["problems"]) or not vectors.enabled():
        return NO_MODEL
    return NOT_LATEST


def selftest_command(as_json: bool) -> int:
    from . import vectors

    if vectors.model_key() is None:
        found = {"ok": False, "error": "의미 검색 모델 파일이 없습니다.", "line": "시험 실패: 의미 검색 모델 파일이 없습니다.",
                 "checks": []}
        code = NO_MODEL
    else:
        try:
            found = vectors.selftest()
        finally:
            vectors.close_service()
        code = OK if found["ok"] else FAILED
    if as_json:
        _print_json(found)
    else:
        print(found["line"])
        for check in found.get("checks", []):
            mark = "맞음" if check["ok"] else "틀림"
            print(f"- {mark}: {check['query']} → {check['got']} ({check['score']})")
    return code


def benchmark_command(device: str, chunks: int, as_json: bool) -> int:
    from . import vectors

    if vectors.model_key() is None:
        found = {"ok": False, "error": "의미 검색 모델 파일이 없습니다.", "line": "장치 시험 실패: 의미 검색 모델 파일이 없습니다.",
                 "rows": [], "chunks": chunks, "device": device}
        code = NO_MODEL
    else:
        if not 1 <= chunks <= vectors.BENCH_MAX:
            print(f"--chunks 는 1에서 {vectors.BENCH_MAX} 사이여야 합니다.", file=sys.stderr)
            return FAILED
        found = vectors.benchmark(device, chunks)
        code = OK if found["ok"] else FAILED
    if as_json:
        _print_json(found)
    else:
        print(found["line"])
        if found.get("rows"):
            print(f"{'장치':<10} {'초당 조각 수':>12} {'일치도':>8} {'최대 메모리':>10}  결과")
            for row in found["rows"]:
                rate = f"{row['rate']:,.1f}" if row.get("rate") else "–"
                parity = f"{row['parity']:.4f}" if isinstance(row.get("parity"), (int, float)) else "–"
                peak = f"{row['peak_mb']:,.0f} MB" if isinstance(row.get("peak_mb"), (int, float)) else "–"
                print(f"{row['name']:<10} {rate:>12} {parity:>8} {peak:>10}  {row['result']}")
    return code
