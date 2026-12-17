"""Loop protection of one question without a count limit (0.8.10).

A question has no limit on model turns and tool calls by default, so a confused model could go on for a long time.
What is caught here is not normal work but going round in circles: the same tool called with the same arguments
and getting the same result `SAME` times, or `FAILS` failures in a row. The first time the model is told once (the
note is added to the tool's result); after that each further repeat is marked (`MARK`, and a `loop` line in the
trace) so the app shows '같은 조회가 반복됩니다' with 계속 / 중지. Nothing is refused or ended here."""
from __future__ import annotations

import hashlib
import json

SAME, FAILS = 3, 5
MARK = "[askdb: 같은 조회 반복]"
NUDGE = ("\n\n[askdb 알림] 같은 도구를 같은 인자로 {n}번 불러 같은 결과를 받았다. 결과는 바뀌지 않는다. 다른 방법으로 "
         "조회하거나, 지금까지의 결과로 report 를 호출해 답하라.")
FAIL_NUDGE = ("\n\n[askdb 알림] 도구 호출이 {n}번 잇달아 실패했다. 같은 방식으로 다시 부르지 말고 오류를 읽고 "
              "방법을 바꾸거나, 지금까지의 결과로 report 를 호출해 답하라.")


def _key(tool: str, args) -> str:
    try:
        text = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(args)
    return f"{tool}\n{text}"


def _digest(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8", "replace")).hexdigest()


class Guard:
    def __init__(self, on_loop=None):
        self.last: tuple[str, str] | None = None  # (call, result) of the last call
        self.same = 0
        self.fails = 0
        self.nudged: set[str] = set()
        self.on_loop = on_loop  # told {"tool", "n", "why"} each time a repeat is marked

    def _mark(self, tool: str, n: int, why: str) -> str:
        if self.on_loop:
            self.on_loop({"tool": tool, "n": n, "why": why})
        return f"\n{MARK} ({tool}, {n}번)"

    def after(self, tool: str, args, text: str, compared: str | None = None) -> str:
        """A call that returned `text` (`compared`: what of it must be the same for a repeat): the text, with a
        note when it repeats itself."""
        self.fails = 0
        now = (_key(tool, args), _digest(text if compared is None else compared))
        self.same = self.same + 1 if now == self.last else 1
        self.last = now
        if self.same < SAME:
            return text
        if now[0] not in self.nudged:
            self.nudged.add(now[0])
            return text + NUDGE.format(n=self.same)
        return text + self._mark(tool, self.same, "same")

    def failed(self, tool: str, args, message: str) -> str:
        """A call that failed with `message`: the message, with a note after FAILS in a row."""
        self.fails += 1
        self.last, self.same = None, 0
        if self.fails < FAILS:
            return message
        if "fails" not in self.nudged:
            self.nudged.add("fails")
            return message + FAIL_NUDGE.format(n=self.fails)
        return message + self._mark(tool, self.fails, "fails")
