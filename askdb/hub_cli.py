"""`askdb hub …` (design agent §13.1): run the hub without a screen and look after it.

The data folder is the same format as the app's (default: the account folder's `hub`). Every command asks
the hub's password (`--password-stdin` reads it from standard input instead). Nothing here prints a
password, registers a service or changes a firewall: the firewall command is printed only.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import getpass
import sys
from pathlib import Path

from . import account, netaddr, ports

# `hub`, `hub_admin` and `hub_listen` need `cryptography`: imported when a command runs, so that
# `askdb` starts without it. `HOURS` and `DIRECTORY` repeat `hub`'s (a test compares them).
HOURS, DIRECTORY = (1, 24, 168), ("open", "closed")

MEMBER_ACTIONS = ("list", "approve", "reject", "block", "unblock", "remove")
WORDS = {"pending": "승인 대기", "active": "사용 중", "blocked": "차단"}


def add_parser(sub) -> None:
    """The `hub` sub-parser of `askdb`."""
    parser = sub.add_parser("hub", help="중계 서버(선택) 실행과 관리")
    actions = parser.add_subparsers(dest="action", required=True)

    def command(name: str, text: str):
        p = actions.add_parser(name, help=text)
        p.add_argument("--data", help="중계 서버 데이터 폴더 (없으면 설정 폴더의 hub)")
        p.add_argument("--password-stdin", action="store_true", help="비밀번호를 표준 입력 한 줄로 받기")
        return p

    p = command("serve", "중계 서버 실행")
    p.add_argument("--port", type=int, help=f"포트 (없으면 지난번 것, 처음에는 {ports.HUB}; 사용 중이면 다음 번호)")
    p.add_argument("--address", help="IP 주소 또는 all (없으면 지난번 것, 처음에는 이 PC 안에서만)")
    p.add_argument("--no-mailbox", action="store_true", help="명단만 운영하고 자료는 맡지 않기")
    p.add_argument("--directory", choices=DIRECTORY, help="명단을 보여 줄지")
    command("invite", "허브 코드 만들기").add_argument("--hours", type=int, choices=HOURS, default=24)
    p = command("members", "등록한 PC 보기·승인·거절·차단·삭제")
    p.add_argument("what", nargs="?", choices=MEMBER_ACTIONS, default="list")
    p.add_argument("id", nargs="?")
    command("stats", "사용량과 한도")
    command("backup", "중계 서버 데이터 백업 (자료 파일은 빼고)").add_argument("file")
    command("password", "비밀번호 바꾸기 (--password-stdin: 지금 것, 새 것 두 줄)")


def data_folder(given: str | None) -> Path:
    return Path(given).expanduser() if given else account.folder() / "hub"


def read_password(from_stdin: bool, prompt: str = "중계 서버 비밀번호: ") -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    try:
        return getpass.getpass(prompt)
    except (EOFError, OSError):
        sys.exit("비밀번호를 입력할 수 없습니다. --password-stdin 을 쓰세요.")


def command(args) -> None:
    from . import hub, hub_admin

    folder = data_folder(args.data)
    try:
        _command(args, folder)
    except (hub.HubError, hub_admin.AdminError) as exc:
        sys.exit(str(exc))
    except OSError as exc:
        sys.exit(f"중계 서버 데이터 폴더를 쓸 수 없습니다: {folder} ({exc.strerror or type(exc).__name__})")


def _command(args, folder: Path) -> None:
    from . import hub, hub_admin

    gate = hub_admin.HubAdmin(folder)
    state = gate.state()
    if state == "broken":
        sys.exit(hub_admin.reset_sentence(folder))
    if state == "fresh" and args.action not in ("serve", "password"):
        sys.exit(f"중계 서버 데이터가 없습니다: {folder}\n먼저 askdb hub serve 를 실행하세요.")
    password = read_password(args.password_stdin, "지금 비밀번호: " if args.action == "password" else
                             "중계 서버 비밀번호: ")
    gate.check(password)
    store = hub.Hub(folder)
    if args.action == "serve":
        serve(args, gate, folder)
    elif args.action == "invite":
        invite(store, args.hours)
    elif args.action == "members":
        members(store, args.what, args.id)
    elif args.action == "stats":
        stats(store)
    elif args.action == "backup":
        target = Path(args.file).expanduser()
        hub._private(target, store.backup_bytes())
        print(f"백업을 만들었습니다: {target}\n(키가 들어 있으니 안전한 곳에 두세요. 보관 중인 자료는 넣지 않았습니다.)")
    elif args.action == "password":
        new = read_password(args.password_stdin, "새 비밀번호: ")
        if not args.password_stdin and read_password(False, "새 비밀번호 확인: ") != new:
            sys.exit("새 비밀번호가 서로 다릅니다.")
        gate.change(password, new)
        print("비밀번호를 바꿨습니다.")


def invite(store, hours: int) -> None:
    found = store.listening()
    if found is None:
        sys.exit("중계 서버가 실행 중이 아닙니다. 먼저 askdb hub serve 를 실행하세요.")
    record, code = store.create_invite(hours, found["port"], found["host"], found["ips"][:3])
    print(code)
    print(f"한 번만 쓸 수 있고 {when(record['expires'])}까지입니다. 등록한 뒤 askdb hub members approve 로 승인하세요.")


def when(at) -> str:
    return dt.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M") if at else "-"


def members(store, what: str, who: str | None) -> None:
    if what == "list":
        found = store.members()
        if not found:
            print("등록한 PC가 없습니다.")
        for m in found:
            digits = f"  확인 숫자 {m['digits']}" if m["state"] == "pending" else ""
            print(f"{m['id']}  {WORDS[m['state']]}  {m['name']}  마지막 접속 {when(m['last_seen'])}{digits}")
        return
    if not who:
        sys.exit(f"어느 PC인지 번호를 적으세요: askdb hub members {what} <id>")
    store.act(who, what)
    print("처리했습니다.")


def stats(store) -> None:
    found = store.usage()
    print(f"보관 중인 자료 {found['packages']}건 ({found['package_bytes']:,}바이트), "
          f"우편 {found['boxed']}통 ({found['boxed_bytes']:,}바이트), 디스크 남은 공간 {found['free_bytes']:,}바이트")
    for m in found["per_member"]:
        print(f"  {m['id']}  {m['name']}  {m['bytes']:,}바이트, 받을 우편 {m['boxed']}통")
    if found["unseen"]:
        print("오래 접속하지 않은 PC (자동으로 지우지 않습니다): " + ", ".join(found["unseen"]))
    print("설정: " + ", ".join(f"{k}={v}" for k, v in found["settings"].items()))


def default_address(gate, last: str | None) -> str:
    """This PC only while the initial password is in use; else the last one, else the recommended."""
    if gate.default_password:
        return "127.0.0.1"
    return last or netaddr.default_address(netaddr.candidates()) or "127.0.0.1"


def serve(args, gate, folder: Path) -> None:
    from . import hub

    overrides = {}
    if args.no_mailbox:
        overrides["mailbox"] = False
    if args.directory:
        overrides["directory"] = args.directory
    if args.port is not None and not ports.valid(args.port):
        sys.exit("포트는 1024~65535 사이의 숫자입니다.")
    store = hub.Hub(folder, overrides=overrides)
    address = hub.check_address(args.address or default_address(gate, store.intent()["address"]))
    gate.check_listen(address)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(store, gate, address, args.port))


async def run(store, gate, address: str, port: int | None, stop=None) -> None:
    """Listen until cancelled (Ctrl+C) or `stop` is set."""
    from . import hub, hub_admin, hub_listen

    runner = hub_listen.Runner()
    await runner.start(store, address, port)
    try:
        store.set_intent(address=address, port=runner.port)
        print(f"중계 서버를 시작했습니다. 주소: {', '.join(runner.ips)}  포트: {runner.port}  데이터: {store.folder}")
        if gate.default_password:
            print(hub_admin.DEFAULT_WARNING + " (askdb hub password)")
        found = hub.firewall(runner.port)
        if found["command"]:
            print("방화벽을 직접 열려면: " + found["command"])
        print(found["note"])
        print(f"허브 코드는 다른 터미널에서: askdb hub invite --data \"{store.folder}\"  (끝내기: Ctrl+C)", flush=True)
        await (stop or asyncio.Event()).wait()
    finally:
        await runner.stop()
