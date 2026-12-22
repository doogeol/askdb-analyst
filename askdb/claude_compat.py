"""Claude Code always runs (docs/claude-always-run.md).

askdb no longer refuses to start Claude Code because of a version number, a `--help` probe, a sign-in
probe or a connection test. It just runs the question. When the installed program rejects one of the
arguments askdb gives it (an older or newer build: "unknown option", an invalid choice), the run is
started again with a reduced set, in a fixed order, and the set that worked is remembered for that
program and version. The answer's 근거 then says '호환 모드' and what was left out.

What is never left out are the locks: the tool server file (`--mcp-config`), the list of tools that
may run (`--allowedTools`), the list that may not (`--disallowedTools`) and the permission mode. When
one of them is refused, its other spelling is tried; when that is refused too, nothing runs and the
person is told why and the one line that fixes it. Every run is watched besides: any tool call that is
not askdb's stops it (backends.OneShotSession), and the work folder is checked when it ends.

Pure functions of an argument list and the program's words, plus a small memory (a file beside the
settings) of what worked; nothing here starts a program.
"""
from __future__ import annotations

import json
import os
import re
import threading

# Optional arguments, dropped one at a time in this order when a run is refused for its arguments and
# the refusal does not name one of them. Each is a nicety or a second layer: the locks below stay.
OPTIONAL = ("--permission-prompts", "--disable-slash-commands", "--effort",
            "--no-session-persistence", "--include-partial-messages", "--verbose", "--strict-mcp-config",
            "--tools", "--model")
# Dropped only when the refusal names them: with `--tools ""` the built-in tools are off, with `--strict-mcp-config`
# no tool server but askdb's is read. A refusal that names nothing never takes these two.
NAMED_ONLY = ("--tools", "--strict-mcp-config")
# The locks: never dropped. A refused one is tried in its other spelling, else the run is refused.
LOCKS = ("--mcp-config", "--allowedTools", "--disallowedTools", "--permission-mode")
ALIASES = {"--allowedTools": "--allowed-tools", "--disallowedTools": "--disallowed-tools"}
# How many values each flag takes; a list flag takes every following word that is not a flag.
VALUES = {"--output-format": 1, "--mcp-config": 1, "--tools": 1, "--permission-mode": 1, "--permission-prompts": 1,
          "--model": 1, "--effort": 1, "--input-format": 1, "--session-id": 1, "--resume": 1, "--max-turns": 1,
          "--setting-sources": 1}
LISTS = ("--allowedTools", "--disallowedTools", "--allowed-tools", "--disallowed-tools")
OUTPUTS = ("stream-json", "json", "text")  # tried in this order when the stream cannot be read
MAX_TRIES = len(OPTIONAL) + len(ALIASES) + len(OUTPUTS) + 2

# What a command-line parser prints for an argument it does not take (commander.js, which Claude Code
# uses, and the usual others). The first group is the flag.
REJECTED = (
    re.compile(r"unknown option[:\s]+['\"`]?(--[A-Za-z][\w-]*)", re.IGNORECASE),
    re.compile(r"unrecognized (?:option|argument)s?[:\s]+['\"`]?(--[A-Za-z][\w-]*)", re.IGNORECASE),
    re.compile(r"unknown argument[s]?[:\s]+['\"`]?(--[A-Za-z][\w-]*)", re.IGNORECASE),
    re.compile(r"unexpected argument[:\s]+['\"`]?(--[A-Za-z][\w-]*)", re.IGNORECASE),
    re.compile(r"option ['\"`]?(--[A-Za-z][\w-]*)[^'\"`\n]*['\"`]? argument ['\"`][^'\"`\n]*['\"`] is invalid", re.IGNORECASE),
    re.compile(r"invalid (?:value|choice)[^\n]{0,80}?(--[A-Za-z][\w-]*)", re.IGNORECASE),
    re.compile(r"(--[A-Za-z][\w-]*)[^\n]{0,40}?(?:is not (?:a )?(?:supported|known|valid))", re.IGNORECASE),
)
INVALID_VALUE = re.compile(r"argument ['\"`][^'\"`\n]*['\"`] is invalid|invalid (?:value|choice)|allowed choices",
                           re.IGNORECASE)
USAGE = re.compile(r"unknown option|unrecognized (?:option|argument)|unknown argument|unexpected argument|"
                   r"is invalid\. allowed choices|invalid (?:value|choice)|^usage:|error: option|"
                   r"too many arguments|missing required argument", re.IGNORECASE | re.MULTILINE)

LOCK_WORDS = {"--mcp-config": "askdb 조회 도구 연결(--mcp-config)", "--allowedTools": "허용 도구 목록(--allowedTools)",
              "--disallowedTools": "금지 도구 목록(--disallowedTools)", "--permission-mode": "권한 방식(--permission-mode)"}
UPDATE = "터미널에서 `claude update` 를 실행해 Claude Code를 업데이트한 뒤 다시 질문하세요."
NO_PROTECTION = ("이 Claude Code가 {what} 옵션을 받지 않아 askdb의 읽기 전용 잠금을 걸 수 없습니다. 잠금 없이는 실행하지 "
                 "않습니다. 해결: " + UPDATE + " (원문: {line})")
NOTHING_LEFT = ("이 Claude Code가 askdb가 주는 옵션을 받지 않습니다. 줄일 수 있는 옵션을 모두 빼도 실행되지 않았습니다. "
                "해결: " + UPDATE + " (원문: {line})")


def fresh() -> dict:
    """The full set: nothing dropped, the usual spellings, dontAsk, the event stream."""
    return {"drop": [], "alias": [], "permission": None, "output": "stream-json", "why": []}


def is_full(state: dict | None) -> bool:
    return not state or (not state["drop"] and not state["alias"] and not state["permission"]
                         and state["output"] == "stream-json")


# --- the argument list as groups --------------------------------------------------------------------

def groups(argv: list[str]) -> list[list[str]]:
    """[["-p"], ["--output-format", "stream-json"], ["--disallowedTools", "Bash", ...], ...]."""
    out: list[list[str]] = []
    index = 0
    while index < len(argv):
        word = argv[index]
        group = [word]
        index += 1
        if word in LISTS:
            while index < len(argv) and not argv[index].startswith("--"):
                group.append(argv[index])
                index += 1
        else:
            for _ in range(VALUES.get(word, 0)):
                if index < len(argv):
                    group.append(argv[index])
                    index += 1
        out.append(group)
    return out


def apply(argv: list[str], state: dict | None) -> list[str]:
    """`argv` as `state` says: optional flags dropped, a lock in its other spelling, another permission
    mode or output format. The locks are never dropped here."""
    if is_full(state):
        return list(argv)
    out: list[str] = []
    for group in groups(argv):
        flag = group[0]
        if flag in state["drop"] and flag not in LOCKS:
            continue
        if flag in state["alias"] and flag in ALIASES:
            group = [ALIASES[flag], *group[1:]]
        elif flag == "--permission-mode" and state["permission"] and len(group) > 1:
            group = [flag, state["permission"]]
        elif flag == "--output-format" and len(group) > 1:
            group = [flag, state["output"]]
        out += group
    if state["output"] != "stream-json":  # the stream's own companions mean nothing without it
        out = [word for group in groups(out) if group[0] not in ("--verbose", "--include-partial-messages")
               for word in group]
    return out


# --- reading a refusal ------------------------------------------------------------------------------

def first_line(text: str) -> str:
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")[:300]


def usage_error(code: int | None, stderr: str, stdout: str, events: int) -> bool:
    """The program stopped at its arguments: it printed no event, did not end well and said so."""
    if events or code == 0:
        return False
    return bool(USAGE.search(stderr or "") or USAGE.search(stdout or ""))


def rejected(text: str) -> tuple[str | None, bool]:
    """(the flag a refusal names, whether it is its value that was refused)."""
    for pattern in REJECTED:
        if match := pattern.search(text or ""):
            return match.group(1), bool(INVALID_VALUE.search(match.group(0)))
    return None, False


def canonical(flag: str) -> str:
    back = {alias: name for name, alias in ALIASES.items()}
    if flag in back:
        return back[flag]
    if flag == "--print":
        return "-p"
    return flag


def step(state: dict, argv: list[str], text: str) -> tuple[dict | None, str | None]:
    """The next set to try after a refusal of the arguments `argv`, or (None, why nothing more can be
    tried) in plain Korean with the program's own line."""
    state = json.loads(json.dumps(state or fresh()))
    line = first_line(text)
    flag, value = rejected(text)
    present = {group[0] for group in groups(argv)}
    if flag:
        flag = canonical(flag)
    if flag in ALIASES or flag in ALIASES.values():
        name = canonical(flag)
        if name not in state["alias"]:
            state["alias"].append(name)
            state["why"].append(f"{name} → {ALIASES[name]}")
            return state, None
        return None, NO_PROTECTION.format(what=LOCK_WORDS[name], line=line)
    if flag == "--permission-mode":
        if value and state["permission"] != "default":
            state["permission"] = "default"
            state["why"].append("권한 방식 dontAsk → default")
            return state, None
        return None, NO_PROTECTION.format(what=LOCK_WORDS[flag], line=line)
    if flag == "--mcp-config":
        return None, NO_PROTECTION.format(what=LOCK_WORDS[flag], line=line)
    if flag == "--output-format" or flag in ("--verbose", "--include-partial-messages") and value:
        return output_step(state, line)
    if flag in OPTIONAL and flag in present and flag not in state["drop"]:
        state["drop"].append(flag)
        state["why"].append(flag)
        return state, None
    if flag and flag in present and flag not in OPTIONAL:  # one we need and cannot leave out (-p, a session's)
        return None, NOTHING_LEFT.format(line=line)
    # A refusal that names nothing we know: the next optional flag that is still given goes.
    for name in OPTIONAL:
        if name in present and name not in state["drop"] and name not in NAMED_ONLY:
            state["drop"].append(name)
            state["why"].append(name)
            return state, None
    if state["output"] != OUTPUTS[-1] and "--output-format" in present:
        return output_step(state, line)
    return None, NOTHING_LEFT.format(line=line)


def output_step(state: dict, line: str = "") -> tuple[dict | None, str | None]:
    """The next output format after the stream could not be read (or was refused)."""
    state = json.loads(json.dumps(state or fresh()))
    at = OUTPUTS.index(state["output"]) if state["output"] in OUTPUTS else 0
    if at + 1 >= len(OUTPUTS):
        return None, NOTHING_LEFT.format(line=line)
    state["output"] = OUTPUTS[at + 1]
    state["why"].append(f"출력 형식 {OUTPUTS[at + 1]}")
    return state, None


def reduced(state: dict | None, argv: list[str]) -> dict:
    """The compatibility set a failed run is tried again with once: every optional flag that is given
    left out but the model, the tool switch-off and the stream's own companion."""
    state = json.loads(json.dumps(state or fresh()))
    present = {group[0] for group in groups(argv)}
    for name in OPTIONAL:
        if name in present and name not in state["drop"] and name not in ("--model", "--tools", "--verbose",
                                                                         "--strict-mcp-config"):
            state["drop"].append(name)
            state["why"].append(name)
    return state


def watched(state: dict | None) -> bool:
    """Whether each tool call of a run with this set can be seen as it happens (the event stream)."""
    return not state or state["output"] == "stream-json"


def full_lock(state: dict | None) -> bool:
    """Built-in tools switched off (`--tools ""`) and dontAsk both still given."""
    return not state or ("--tools" not in state["drop"] and not state["permission"])


def protection(state: dict | None) -> str | None:
    """Why a run with this set would not be protected enough, or None. Without the event stream no call
    can be stopped as it happens, so the full lock must then hold: tools off, dontAsk."""
    if watched(state):
        return None
    if not full_lock(state):
        return ("이 Claude Code에서는 실행 중 도구 호출을 볼 수 없고(--output-format stream-json 실패) 도구를 끄는 옵션도 "
                "받지 않아, 잠금을 확인할 수 없습니다. 해결: " + UPDATE)
    return None


def note(state: dict | None, version: str | None = None) -> str | None:
    """The line of the 근거: what was left out or changed, and that the locks held. None for the full set."""
    if is_full(state):
        return None
    what = ", ".join(dict.fromkeys(state["why"])) or "옵션 조정"
    who = f"이 Claude Code({version})" if version else "이 Claude Code"
    return (f"호환 모드: {who}가 받지 않는 옵션을 조정해 실행했습니다({what}). 읽기 전용 잠금(허용·금지 도구 목록, "
            "권한 방식)과 실행 중 도구 감시는 그대로입니다.")


# --- the memory of what worked, per program and version ------------------------------------------------

FILE = "claude-compat.json"
_lock = threading.Lock()
_memory: dict[str, dict] = {}
_loaded = False


def key_of(path: str | None, version: str | None) -> str:
    """The program, its version and the file's size and time: a program replaced under the same name and version
    is another program."""
    try:
        found = os.stat(path) if path else None
        stamp = f"{found.st_size}:{found.st_mtime_ns}" if found else ""
    except OSError:
        stamp = ""
    return f"{os.path.normcase(str(path or ''))}|{version or '?'}|{stamp}"


def _file():
    from . import account

    return account.folder() / FILE


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    if isinstance(data, dict):
        for key, state in data.items():
            if valid(state):
                _memory[str(key)] = state


def valid(state) -> bool:
    return (isinstance(state, dict) and all(isinstance(state.get(k), list) for k in ("drop", "alias", "why"))
            and all(isinstance(x, str) for k in ("drop", "alias", "why") for x in state[k])
            and state.get("permission") in (None, "default") and state.get("output") in OUTPUTS
            and not set(state["drop"]) & set(LOCKS))


def remembered(path: str | None, version: str | None) -> dict | None:
    with _lock:
        _load()
        state = _memory.get(key_of(path, version))
        return json.loads(json.dumps(state)) if state else None


def remember(path: str | None, version: str | None, state: dict | None) -> None:
    """Keep the set that worked (None or the full set: forget it). A file that cannot be written is
    no reason to stop: the memory of this process still holds it."""
    with _lock:
        _load()
        key = key_of(path, version)
        if not is_full(state) and not version:  # a weakened set is never kept for a program of unknown version
            return
        if is_full(state):
            if _memory.pop(key, None) is None:
                return
        else:
            _memory[key] = json.loads(json.dumps(state))
        try:
            target = _file()
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_text(json.dumps(_memory, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
            os.replace(temporary, target)
        except OSError:
            pass


def forget() -> None:
    global _loaded
    with _lock:
        _memory.clear()
        _loaded = False


# --- the program's own words, said plainly ----------------------------------------------------------

NOISE = re.compile(r"^\s*(?:\[?debug\]?|\[?info\]?|\[?trace\]?|warn(?:ing)?:? .*deprecat|\(node:\d+\)|"
                   r"at .+:\d+:\d+\)?$|npm (?:warn|notice))", re.IGNORECASE)


MODEL_WARNING = "[claude-code:unrecognized_model]"


def without_model_warnings(text: str) -> str:
    """Claude Code still sends the request. The model alias in its warning is not an error signal."""
    if MODEL_WARNING not in text:
        return text
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(MODEL_WARNING))


def failure_text(error: str | None, stderr: str) -> str:
    """Use the same evidence for the explanation, limit detection and retry decision."""
    return f"{without_model_warnings(error or '')}\n{without_model_warnings(stderr)[-2000:]}"


def real_line(error: str | None, stderr: str, stdout: str = "") -> str:
    """The line in which the program itself said what went wrong: its error event first, then the last
    line of its stderr that is not noise (debug lines, stack frames, deprecation warnings)."""
    event = first_line(without_model_warnings(error or "").strip())
    if event and event != "unknown_error":
        return event
    for text in (stderr, stdout):
        lines = [line.strip() for line in without_model_warnings(text or "").splitlines() if line.strip()]
        lines = [line for line in lines if not NOISE.search(line) and not line.startswith("{")]
        if lines:
            return lines[-1][:300]
    return event
