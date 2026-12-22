"""`askdb research PROJECT "질문"`: a 딥리서치 from the command line, for scripting.

Progress goes to stderr, one line per change; the report's path to stdout at the end. Ctrl+C stops it
(the steps done so far are kept: `--resume ID` goes on). Without `--yes` the clarifying questions and
the plan are asked on the terminal; `--yes` skips the questions and starts the plan at once.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from . import report_layout, research
from . import research_plan as rp
from .config import Project


def scopes_of(text: str | None) -> list[str] | None:
    if not text:
        return None
    names = [part.strip() for part in text.split(",") if part.strip()]
    wrong = [n for n in names if n not in rp.SCOPES]
    if wrong or not names:
        raise SystemExit(f"--scope 는 {', '.join(rp.SCOPES)} 중에서 쉼표로 고릅니다: {', '.join(wrong) or text}")
    return names


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def show_plan(store: research.Store) -> None:
    plan = store.plan()
    say("계획:")
    for q in plan["questions"]:
        where = ", ".join(rp.SCOPES[s] for s in q["scopes"] if s in rp.SCOPES)
        say(f"  [{q['id']}] {q['text']}  ({where})")
    estimate = store.state().get("estimate")
    if estimate:
        say(f"  {estimate['text']}")


def ask_line(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def run(project: Project, args) -> int:
    """The exit code: 0 when the report was written."""
    if not project.warehouse.exists():
        raise SystemExit("먼저 `askdb sync` 를 실행하세요.")
    interactive = not args.yes
    if interactive and not sys.stdin.isatty():
        raise SystemExit("확인 없이 진행하려면 --yes 를 붙이세요.")
    scopes = scopes_of(args.scope)
    if args.resume:
        store = research.Store(project, args.resume).must_exist()
        shown = research.view(project, store.id)
        if shown["status"] == "elsewhere":
            raise SystemExit("다른 곳에서 진행 중인 조사입니다.")
    else:
        if not args.question or not args.question.strip():
            raise SystemExit("질문을 적어 주세요.")
        store = research.new_store(project, None, args.question.strip())
        state = store.state()
        if scopes:
            state["scope_limit"] = scopes
        if args.yes:
            state["confirm"] = False
        store.save_state(state)
    say(f"딥리서치 {store.id}: {store.state()['question']}")
    last = [""]

    def changed(_rid: str) -> None:
        state = store.state()
        line = f"[{research.PHASE_WORDS.get(state['phase'], state['phase'])}] {state.get('last_activity') or ''}" \
               f" · 모델 호출 {state.get('calls', 0)}/{state.get('max_calls') or '제한 없음'}"
        if line != last[0]:
            last[0] = line
            say(line)

    def engine() -> research.Engine:
        return research.Engine(project, store.id, on_change=changed, owner="cli", scopes=scopes,
                               skip_clarify=args.yes, approve=args.yes, choice=choice)

    from . import apps

    with apps.purpose("terminal"):  # an app connection answers here only when "terminal" is switched on
        saved = store.state().get("picked")
        try:
            choice = research.select_choice(project, saved=saved)
        except research.ResearchError as exc:
            say(exc.message)
            return 1
        if args.resume:
            research.prepare_continue(project, store.id)
        if saved is None:
            research.save_choice(store, choice)
        while True:
            try:
                state = asyncio.run(engine().run())
            except KeyboardInterrupt:
                say(f"중지했습니다. 이어서 하려면: askdb research {project.root} --resume {store.id}")
                return 1
            if state["status"] == "clarifying" and interactive:
                answers = [ask_line(f"{q}\n> ") for q in state["clarify"]["questions"]]
                research.answer_clarify(project, store.id, answers, skip=not any(a.strip() for a in answers))
                continue
            if state["status"] == "waiting_plan":
                show_plan(store)
                if interactive and ask_line("이 계획으로 시작할까요? [Y/n] ").strip().lower() in ("n", "no", "아니오"):
                    say(f"멈췄습니다. 계획은 화면에서 고친 뒤 이어서 할 수 있습니다: --resume {store.id}")
                    return 1
                research.approve(project, store.id)
                continue
            break
    if state["status"] != "done":
        say(state.get("stop_reason") or state.get("error") or research.STATUS_WORDS.get(state["status"], state["status"]))
        say(f"이어서 하려면: askdb research {project.root} --resume {store.id}")
        return 1
    path = store.dir / "report.md"
    if args.out:
        target = Path(args.out).expanduser()
        fmt = target.suffix.lstrip(".").lower()
        target.write_bytes(report_layout.export(path.read_text(encoding="utf8"), state.get("numbered", True),
                                               fmt if fmt in report_layout.MIME else "md", state.get("writing_style")))
        path = target
    check = state.get("check") or {}
    say(f"완료: 근거 {len(store.ledger().sources)}개, 모델 호출 {state['calls']}회, "
        f"확인 필요 {check.get('unverified', 0) + len(check.get('unknown_ids') or [])}곳")
    print(path)
    return 0
