"""askdb command line."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import backends, evals, osdep, sources
from .config import Project
from .db import QueryError, run_query


def prompt_lines():
    print("질문을 입력하세요 (빈 줄이면 종료)")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not line:
            return
        yield line


def review(project: Project) -> None:
    """What a human still has to confirm."""
    queries = {
        "정의 문제": "SELECT content FROM agents.root WHERE section='problem' ORDER BY ord",
        "검수 안 된 지표": "SELECT name, status, error FROM agents.metrics WHERE status <> 'reviewed'",
        "추정 조인": "SELECT left_table||'.'||left_column, right_table||'.'||right_column, match_ratio "
                   "FROM agents.joins WHERE status = 'inferred'",
        "검수 안 된 테이블": "SELECT table_name, grain FROM agents.tables WHERE status <> 'reviewed'",
        "적재하지 않은 항목": "SELECT source, path, reason FROM agents.skipped",
    }
    for title, sql in queries.items():
        result = run_query(project.warehouse, sql, max_rows=50)
        print(f"\n## {title} ({len(result['rows'])}{'+' if result['truncated'] else ''})")
        for row in result["rows"]:
            print("  - " + " | ".join(str(v) for v in row if v is not None))
    print(f"\n확정하려면 {project.overrides} 에 status: reviewed 로 적고 다시 sync 하세요.")


def settings_command(backend: str | None, model: str | None) -> None:
    try:
        changes = {}
        if backend is not None:
            changes["backend"] = None if backend == "none" else backend
        if model is not None:
            settings, _ = backends.load_settings()
            target = backends.choose({**settings, **changes}).backend
            if target is None:
                sys.exit("모델을 지정할 연결 방식이 없습니다. --backend 를 함께 지정하세요.")
            changes[target] = {"model": model}
        if changes:
            backends.update_settings(changes)
        print(backends.describe_settings())
    except (ValueError, backends.BackendError) as exc:
        sys.exit(str(exc))


def main(argv: list[str] | None = None) -> None:
    osdep.utf8_output()
    parser = argparse.ArgumentParser(prog="askdb", description="폴더·GitHub 저장소를 대상으로 한 AI 데이터 분석")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("project", help="프로젝트 폴더")
        return p

    command("init", "새 프로젝트 만들기")
    p = command("add", "대상 추가: 로컬 폴더, GitHub 저장소 또는 웹사이트")
    p.add_argument("target")
    p.add_argument("--name")
    p.add_argument("--exclude", action="append", help="제외할 파일 패턴(반복 가능)")
    p.add_argument("--include", action="append", help="이 패턴의 파일만 적재(반복 가능)")
    p.add_argument("--no-verify", action="store_true", help="GitHub 저장소·웹사이트 접근 확인 생략")
    pages = p.add_mutually_exclusive_group()
    pages.add_argument("--max-pages", type=int, help="웹사이트에서 모을 최대 페이지 수 (1~500, 기본 50)")
    pages.add_argument("--single", dest="max_pages", action="store_const", const=1, help="웹사이트의 이 페이지만")
    p = command("sync", "대상을 웨어하우스로 복제·정제")
    p.add_argument("--no-pull", action="store_true")
    p.add_argument("--strict", action="store_true", help="정의 문제가 있으면 기존 웨어하우스 유지")
    p.add_argument("--progress", action="store_true", help="진행 상황을 한 줄에 JSON 하나씩 출력")
    command("review", "사람이 검수할 항목 보기")
    p = command("sql", "읽기 전용 SQL 실행")
    p.add_argument("query")
    p = command("ask", "한 번 질문")
    p.add_argument("question")
    command("chat", "대화형 질문")
    p = command("mcp", "MCP 서버(stdio) 실행")
    p.add_argument("--trace", metavar="FILE", help=argparse.SUPPRESS)
    p = command("eval", "평가 셋 실행")
    p.add_argument("--gold-only", action="store_true", help="모델 호출 없이 정답 SQL만 확인")
    p.add_argument("--repeat", type=int, default=1)
    p = sub.add_parser("web", help="웹 화면 실행 (이 컴퓨터에서만 접속)")
    p.add_argument("workspace", nargs="?", default="projects", help="프로젝트들의 상위 폴더")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="브라우저를 열지 않음")
    p.add_argument("--window", choices=["app", "browser"], default="browser",
                   help="여는 방식: app 은 Edge·Chrome 의 전용 창 (ASKDB_WINDOW 가 있으면 그 값)")
    p = sub.add_parser("doctor", help="AI 연결 진단 결과 출력 (붙여 넣어 보낼 수 있음)")
    p.add_argument("--no-model", action="store_true", help="모델에 아무것도 보내지 않음")
    p.add_argument("--output", metavar="FILE", help="결과를 UTF-8 파일로 저장 (Windows PowerShell 에서 권장)")
    p = sub.add_parser("settings", help="AI 연결 설정 보기·바꾸기")
    p.add_argument("--backend", choices=[*backends.BACKENDS, "none"])
    p.add_argument("--model", help='모델 ID ("" 이면 기본 모델)')
    args = parser.parse_args(argv)
    if args.command == "doctor":
        text, ok = backends.doctor(not args.no_model)
        if args.output:
            try:
                Path(args.output).write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                sys.exit(f"진단 결과를 저장하지 못했습니다: {args.output} ({exc.strerror})")
            print(f"진단 결과를 저장했습니다: {args.output}")
        else:
            print(text, end="")
        sys.exit(0 if ok else 1)
    if args.command == "settings":
        settings_command(args.backend, args.model)
        return
    if args.command == "web":
        from .web import serve

        serve(Path(args.workspace), args.port, not args.no_open, args.window)
        return
    project = Project(args.project)

    if args.command == "init":
        project.init()
        print(f"프로젝트를 만들었습니다: {project.root}")
    elif args.command == "add":
        entry = sources.add(project, args.target, args.name, args.exclude, args.include,
                            verify=not args.no_verify, max_pages=args.max_pages)
        if entry.get("network") == "private":
            print("내부망 주소로 확인했습니다. 이 호스트 밖으로는 나가지 않습니다.")
        print(f"추가: {entry}\n이제 `askdb sync {args.project}` 를 실행하세요.")
    elif args.command == "sync":
        from .model import sync

        def emit(event: dict) -> None:
            print(json.dumps(event, ensure_ascii=False), flush=True)

        stats = sync(project, pull=not args.no_pull, strict=args.strict,
                     progress=emit if args.progress else None)
        if args.progress:
            emit({"stage": "done", "stats": stats})
        else:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
    elif args.command == "mcp":
        from .mcp_server import serve

        trace = Path(args.trace).resolve() if args.trace else None
        if trace is not None and not trace.is_file():
            sys.exit("trace 파일이 없습니다")
        serve(project, trace)
    elif args.command == "eval":
        ok = evals.check_gold(project) if args.gold_only else evals.run(project, args.repeat)
        sys.exit(0 if ok else 1)
    else:
        try:
            if args.command == "review":
                review(project)
            elif args.command == "sql":
                print(json.dumps(run_query(project.warehouse, args.query), ensure_ascii=False, indent=2))
            else:
                from .agent import analyst, render_text

                if not project.warehouse.exists():
                    raise QueryError("먼저 `askdb sync` 를 실행하세요.")
                questions = [args.question] if args.command == "ask" else prompt_lines()
                asyncio.run(analyst(project, questions,
                                    lambda _, a: print(render_text(a)), verbose=True))
        except QueryError as exc:
            sys.exit(str(exc))
