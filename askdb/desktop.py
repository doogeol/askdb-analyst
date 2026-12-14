"""What the packaged executable does when it is started with no arguments (double-click):
run the web app and keep the window open long enough to read what went wrong.

Only the standard library is imported up here, so that a broken bundle is reported too.
"""
from __future__ import annotations

import traceback

from . import osdep

STARTING = """askdb 를 시작합니다. 잠시 후 askdb 창이 열립니다.

- 사용하는 동안 이 창을 닫지 마세요.
- 끝내려면 이 창을 닫거나 Ctrl+C 를 누르세요.
- 창이 열리지 않으면 아래에 표시되는 주소를 복사해 여세요.
- 프로젝트 저장 위치: {workspace} ({how})
"""
FAILED = "\naskdb 를 시작하지 못했습니다."
SEND = "이 창의 내용을 그대로 복사해 담당자에게 보내 주세요."
CLOSE = "\nEnter 키를 누르면 창이 닫힙니다."


def wait_for_enter() -> None:
    try:
        print(CLOSE, flush=True)
        input()
    except (EOFError, OSError, KeyboardInterrupt, RuntimeError):  # no console to read from
        pass


def main() -> None:
    try:
        osdep.utf8_output()
        from . import location

        place = location.resolve(None, True)  # only to say where; `serve` resolves again and prepares it
        print(STARTING.format(workspace=place.path, how=place.how), flush=True)
        from .web import serve

        serve(None, window="app")
    except KeyboardInterrupt:  # Ctrl+C while still starting
        return
    except SystemExit as exc:  # a message meant for the user
        if exc.code in (None, 0):
            return
        print(f"{FAILED}\n{exc.code}", flush=True)
        wait_for_enter()
        raise SystemExit(1) from None
    except Exception:
        print(f"{FAILED} {SEND}\n", flush=True)
        traceback.print_exc()
        wait_for_enter()
        raise SystemExit(1) from None
