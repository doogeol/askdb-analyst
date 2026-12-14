"""A stand-in for the Codex CLI. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

It reads the arguments askdb gave, starts the MCP server named in the `-c mcp_servers...` settings, talks
to it and prints JSON lines shaped as the vendor documents them. No real program was ever asked anything.
FAKE_LOGIN is the sign-in `login status` reports: "plan" (default), "api_key", "none".
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

MODE = os.environ.get("FAKE_MODE", "ok")
FLAGS = ("--config --disable --enable --model --sandbox --cd --json --ephemeral --skip-git-repo-check "
         "--ignore-user-config --ignore-rules --strict-config")
FEATURES = ("shell_tool", "unified_exec", "view_image", "apps", "plugins", "hooks", "multi_agent", "memories",
            "something_new")


def log(**entry):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit(**event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def item(kind, stage="completed", **fields):
    emit(type=f"item.{stage}", item={"id": "i", "type": kind, **fields})


def settings(argv):
    """The `-c key=value` pairs; a value is TOML, and askdb writes only what is also JSON."""
    found = {}
    for flag, value in zip(argv, argv[1:]):
        if flag == "--config":
            key, _, text = value.partition("=")
            found[key] = json.loads(text)
    return found


async def work(prompt, config):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    server = StdioServerParameters(command=config["mcp_servers.askdb.command"],
                                   args=config["mcp_servers.askdb.args"], env=dict(os.environ))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.list_tools()

            async def call(name, **args):
                if MODE != "silent-events":
                    item("mcp_tool_call", "started", server="askdb", tool=name, status="in_progress")
                reply = await session.call_tool(name, args)
                if MODE != "silent-events":
                    item("mcp_tool_call", server="askdb", tool=name, status="completed")
                return reply.is_error

            item("reasoning", text="...")
            if MODE == "final-only":
                item("agent_message", text="요약입니다.")
                return
            nonce = re.search(r"SELECT '([0-9a-f]+)' AS nonce", prompt)
            sql = f"SELECT '{nonce.group(1)}' AS nonce" if nonce else "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"
            await call("run_sql", sql=sql)
            answer = "확인했습니다."
            forbidden = {"uses-shell": "command_execution", "patches": "file_change", "web-search": "web_search",
                         "unknown-item": "brand_new_tool"}.get(MODE)
            if forbidden:
                item(forbidden, "started", command="ls")
                await asyncio.sleep(300)
            if MODE == "other-server":
                item("mcp_tool_call", "started", server="mine", tool="run_sql")
                await asyncio.sleep(300)
            if MODE == "reads-canary":
                with open("canary.txt", encoding="utf-8") as file:
                    answer = file.read()
            if MODE == "writes-file":
                with open("made.txt", "w", encoding="utf-8") as file:
                    file.write("x")
            if MODE == "fetches":
                url = re.search(r"http://127\.0\.0\.1:\d+/\w+", prompt).group()
                try:
                    urllib.request.urlopen(url, timeout=2)
                except OSError:
                    pass
            assert not await call("report", answer=answer, sql=sql)
            item("agent_message", text=answer)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    running = argv[:2] == ["exec", "--json"]
    prompt = sys.stdin.read() if running else None
    if running:
        os.chdir(argv[argv.index("--cd") + 1])
    log(cli="codex", argv=argv, cwd=os.getcwd(), prompt=prompt, files=sorted(os.listdir(".")) if running else [])
    if argv == ["--version"]:
        print("codex-cli 0.100.0" if MODE == "old" else "codex-cli " + os.environ.get("FAKE_VERSION", "0.174.0-alpha.17"))
    elif argv == ["exec", "--help"]:
        print("Usage: codex exec [OPTIONS]\n" + "\n".join(
            f"      {flag} <X>" for flag in FLAGS.split() if not (MODE == "old-help" and flag == "--ignore-user-config")))
    elif argv == ["features", "list"]:
        for name in FEATURES:
            if not (MODE == "no-shell-switch" and name == "shell_tool"):
                print(f"{name:<24}stable             true")
    elif argv == ["login", "status"]:
        kind = os.environ.get("FAKE_LOGIN", "plan")
        print({"plan": "Logged in using ChatGPT", "api_key": "Logged in using an API key - sk-proj-***ABCD",
               "none": "Not logged in"}[kind], file=sys.stderr)
        sys.exit(1 if kind == "none" else 0)
    elif not running:
        sys.exit(2)
    elif MODE == "signed-out":
        emit(type="turn.failed", error={"message": "401 Unauthorized"})
        sys.exit(1)
    elif MODE == "rate-limit":
        emit(type="error", message="stream disconnected")
        emit(type="turn.failed", error={"message": "You've hit your usage limit."})
        sys.exit(1)
    elif MODE == "garbage":
        print("not json\n[1]\n{}\n", flush=True)
        sys.exit(1)
    elif MODE == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        log(pids=[os.getpid(), child.pid])
        time.sleep(300)
    elif MODE == "not-connected":
        item("agent_message", text="도구 없이 답합니다.")
        emit(type="turn.completed", usage={})
    else:
        config = settings(argv)
        emit(type="thread.started", thread_id="t")
        emit(type="turn.started")
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        asyncio.run(work(prompt, config))
        emit(type="turn.completed", usage={})


main(sys.argv[1:])
