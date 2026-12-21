"""The one place a scheduled job asks a model (design-agent §4.3); the tests replace `run_model`.

A job resolves its connection like any other work (the `sched` feature of 용도별 연결, or the job's own).
An app connection is used only while 설정 › AI 연결 › 더 넓게 쓰기 has 예약 작업 switched on (with the consent of
the current text) and its caps leave room; the work inside is marked as `sched`, never as a click, so the
app's own guards count it. One ticket of the run queue per call, at background priority (a person's question goes first), given back
when the call ends.
A plan or rate limit ends the run: nothing is retried.
"""
from __future__ import annotations

import time

from . import app_usage, apps, backends, connections, runq, wiki_build

PURPOSE = "sched"


class Refused(Exception):
    """The job cannot run with this connection now; str() is the reason for the person."""


class Limited(Exception):
    """A plan, rate or own limit: the run ends; str() is the reason."""


def resolve(project, job: dict):
    """The `backends.Choice` this job would use now, or Refused / Limited."""
    settings, file_error = backends.load_settings()
    request = ({"connection": job["connection"], "model": job.get("model"), "effort": None}
               if job.get("connection") else None)
    try:
        if job.get("model") and not request:
            selected = connections.named_level(settings, project, PURPOSE, None, None)
            backend = selected[1] if selected else backends.choose(settings).backend
            request = {"connection": backend, "model": job["model"]}
        choice = connections.require(settings, project, PURPOSE, request=request, file_error=file_error)
        if job.get("model") and choice.model != job["model"]:
            raise Refused("선택한 연결에서 이 모델을 사용할 수 없습니다. 모델 이름을 확인하거나 비워 두세요.")
    except connections.ConnectionUnavailable as exc:
        raise Refused(connections.refusal_text(exc.refusal).split("\n")[0]) from None
    except backends.BackendError as exc:
        raise Refused(str(exc)) from None
    if choice.backend in apps.ADAPTERS:
        check_app(choice.backend)
    if until := connections.backoff_until(choice.backend):
        raise Limited(f"사용 한도나 요청 제한으로 {time.strftime('%H:%M', time.localtime(until))}까지 쉬는 중입니다.")
    return choice


def check_app(app: str) -> None:
    state = app_usage.wider(app)["features"][PURPOSE]
    if not state["on"] or state["version"] != app_usage.TEXT_VERSION:
        raise Refused(apps.UNATTENDED)
    if reason := app_usage.refusal(app, PURPOSE):
        raise Limited(reason)


def limited(text: str) -> bool:
    return bool(connections.RATE_LIMIT.search(text or ""))


async def run_model(ctx, job: dict, purpose: str, prompt: str, *, project, choice) -> str:
    """One call of the model (`purpose`: "plan" or "write"; the prompt's last line names the report tool).
    Raises `backends.Cut` for a cut reply (the caller continues it), `Limited`, or `backends.BackendError`."""
    if until := connections.backoff_until(choice.backend):
        raise Limited(f"사용 한도나 요청 제한으로 {time.strftime('%H:%M', time.localtime(until))}까지 쉬는 중입니다.")
    began = time.monotonic()
    async with ctx.slots.take(choice.backend, priority=runq.BACKGROUND):
        try:
            with apps.purpose(PURPOSE), wiki_build.empty_project() as root:  # no data is reachable from the call
                reply = await backends.complete(choice, prompt, root)
        except backends.Cut:
            raise
        except backends.BackendError as exc:
            connections.note_use(choice.backend, False, str(exc), seconds=time.monotonic() - began)
            if limited(str(exc)):
                raise Limited(str(exc)) from None
            raise
    connections.note_use(choice.backend, True, None, seconds=time.monotonic() - began)
    return reply
