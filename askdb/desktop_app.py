"""The start of `askdb-app`, the executable without a console (docs/design-desktop-app.md §8).
Only the standard library is imported up here, so that a broken bundle is reported too."""
from __future__ import annotations

import os
import sys
import traceback

from . import osdep

LOG = "app.log"


def log_to_file() -> str:
    """Without a console there are no standard streams: give them a file in the config folder."""
    folder = os.environ.get("ASKDB_CONFIG_DIR") or str(osdep.config_home())
    path = os.path.join(folder, LOG)
    try:
        os.makedirs(folder, exist_ok=True)
        handle = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w",
                           encoding="utf-8", errors="replace", buffering=1, newline="\n")
    except OSError:
        handle = open(os.devnull, "w", encoding="utf-8", newline="\n")
    sys.stdout = sys.stderr = handle
    if sys.stdin is None:
        sys.stdin = open(os.devnull, encoding="utf-8")
    return path


def main(arguments: list[str]) -> None:
    arguments = [word for word in arguments if not word.startswith("-psn")]  # old Finder's own
    if arguments and arguments != ["--login"]:  # a command: the console program's words
        from .cli import main as cli_main

        cli_main(arguments)
        return
    path = log_to_file()
    try:
        from .shell import main as shell_main

        shell_main(login="--login" in arguments)
    except SystemExit as exc:  # a message meant for the person
        if exc.code not in (None, 0):
            osdep.ask_box(str(exc.code), question=False)
            raise
    except Exception:
        traceback.print_exc()
        osdep.ask_box(f"askdb 를 시작하지 못했습니다. 다음 파일을 담당자에게 보내 주세요.\n{path}", question=False)
        raise SystemExit(1) from None
