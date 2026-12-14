"""A stand-in for `ssh`: it connects to no host. It records how it was called, forwards a local port
to a Unix socket on this machine, and runs the command here with another HOME, as the "server".

`FAKE_SSH` names a folder: `mode` (what to do), `calls.jsonl` (what was asked), `pids`."""
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

folder = Path(os.environ["FAKE_SSH"])
argv = sys.argv[1:]
mode = (folder / "mode").read_text(encoding="utf-8").strip() if (folder / "mode").exists() else "ok"

options, forward, rest, at = [], None, [], 0
while at < len(argv):
    word = argv[at]
    if word == "--":
        rest = argv[at + 1:]
        break
    if word in ("-o", "-p", "-L"):
        if word == "-L":
            forward = argv[at + 1]
        options += argv[at:at + 2]
        at += 2
    else:
        options.append(word)
        at += 1

with open(folder / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "env": {k: v for k, v in os.environ.items() if k.startswith("ASKDB_")}}) + "\n")

if "-G" in options:
    aliases = json.loads((folder / "aliases.json").read_text()) if (folder / "aliases.json").exists() else {}
    host = rest[0].rpartition("@")[2]
    print(f"user someone\nhostname {aliases.get(host, host)}\nport 22")
    sys.exit(0)

FAILURES = {
    "unknown_host": ("No ED25519 host key is known for db and you have requested strict checking.\n"
                     "Host key verification failed.", 255),
    "changed_host": ("@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.", 255),
    "denied": ("me@db: Permission denied (publickey,password).", 255),
    "unresolved": ("ssh: Could not resolve hostname db: nodename nor servname provided", 255),
    "no_askdb": ("bash: line 1: .local/bin/askdb: No such file or directory", 127),
    "old": ("usage: askdb [-h] {init,add} ...\naskdb: error: argument command: invalid choice: 'remote'", 2),
}
if mode in FAILURES:
    text, status = FAILURES[mode]
    print(text, file=sys.stderr)
    sys.exit(status)

listener = None
if forward:
    host, port, target = forward.split(":", 2)
    if mode == f"busy {port}":
        print(f"bind [{host}]:{port}: Address already in use\nCould not request local forwarding.", file=sys.stderr)
        sys.exit(255)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((host, int(port)))
    except OSError:
        print(f"bind [{host}]:{port}: Address already in use\nCould not request local forwarding.", file=sys.stderr)
        sys.exit(255)
    listener.listen(16)


def pipe(source, sink) -> None:
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    finally:
        try:
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def accept() -> None:
    while True:
        try:
            near, _ = listener.accept()
        except OSError:
            return
        far = socket.socket(socket.AF_UNIX)
        try:
            far.connect(target)
        except OSError as exc:
            print(f"channel 2: open failed: connect failed: {exc.strerror}", file=sys.stderr, flush=True)
            near.close()
            continue
        for one, other in ((near, far), (far, near)):
            threading.Thread(target=pipe, args=(one, other), daemon=True).start()


if listener is not None:
    threading.Thread(target=accept, daemon=True).start()

command = rest[1:]  # [askdb path, remote, attach, --protocol, n]
server = json.loads((folder / "server.json").read_text(encoding="utf-8"))
child = subprocess.Popen([sys.executable, "-m", "askdb", *command[1:]], env=server)
with open(folder / "pids", "a", encoding="utf-8") as pids:
    pids.write(f"{os.getpid()} {child.pid}\n")
try:
    sys.exit(child.wait())
finally:
    child.kill()
