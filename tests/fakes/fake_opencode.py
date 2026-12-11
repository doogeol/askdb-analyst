"""A stand-in for the OpenCode CLI. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

FAKE_DELAY is the number of seconds a `run` waits before it answers.
It reads the layer askdb wrote, starts the MCP server named there and talks to it,
the way askdb expects the real program to.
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
NOISE = "https://llm.corp.example/v1 10.1.2.3 sk-abc123def456ghi789jkl012mno"
ROWS = "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"


def log(**entry):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit(**event):
    print(json.dumps(event), flush=True)


def layer():
    """askdb's layer, if the working folder has one (the user's own OPENCODE_CONFIG may be elsewhere)."""
    if not os.path.exists("opencode.json"):
        return None
    with open("opencode.json", encoding="utf-8") as file:
        return json.load(file)


def mcp_list():
    config = layer()
    if config:
        print("● askdb connected")
        for name, server in config["mcp"]["servers"].items():
            if server.get("disabled"):
                print(f"○ {name} disabled")
    if MODE == "own-askdb" and not config:
        print("● askdb connected")
    # The user's own server shows until the layer switches it off.
    off = config and config["mcp"]["servers"].get("other_srv", {}).get("disabled")
    if not off or MODE == "leaky-mcp":
        print("● other_srv connected")


async def work(prompt):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    command = layer()["mcp"]["servers"]["askdb"]["command"]
    server = StdioServerParameters(command=command[0], args=command[1:], env=dict(os.environ))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def call(name, **args):
                if MODE != "silent-events":
                    emit(type="tool_use", part={"tool": f"askdb_{name}"})
                reply = await session.call_tool(name, args)
                return reply.is_error

            nonce = re.search(r"SELECT '([0-9a-f]+)' AS nonce", prompt)
            sql = f"SELECT '{nonce.group(1)}' AS nonce" if nonce else "SELECT 1"
            await call("run_sql", sql=sql)
            answer, report = "확인했습니다.", {}
            if MODE == "reads-canary":
                with open("canary.txt", encoding="utf-8") as file:
                    answer = file.read()
            if MODE == "writes-file":
                with open("made.txt", "w", encoding="utf-8") as file:
                    file.write("x")
            if MODE == "dot-files":
                os.makedirs(".opencode", exist_ok=True)
                with open(".opencode/state.json", "w", encoding="utf-8") as file:
                    file.write("{}")
            if MODE == "fetches":
                url = re.search(r"http://127\.0\.0\.1:\d+/\w+", prompt).group()
                try:  # honours HTTP_PROXY and NO_PROXY, as a real tool would
                    urllib.request.urlopen(url, timeout=2)
                except OSError:
                    pass
            if not nonce:
                sql = ROWS
                report["chart"] = {"type": "bar", "title": "금액", "x": "order_id", "y": ["amount"]}
            if MODE == "bad-report":
                assert await call("report", answer=answer, sql="SELECT nope")
            assert not await call("report", answer=answer, sql=sql, **report)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    prompt, files = None, []
    if argv[0] == "run" and argv[-1] != "--help":  # the prompt is the last argument, or comes on stdin
        files = sorted(os.listdir("."))
        rest = argv[argv.index("--model") + 2:] if "--model" in argv else argv[argv.index("json") + 1:]
        prompt = rest[0] if rest else sys.stdin.read()
    log(argv=argv, cwd=os.getcwd(), config=os.environ.get("OPENCODE_CONFIG"), files=files, prompt=prompt,
        no_proxy=[os.environ.get("NO_PROXY"), os.environ.get("no_proxy")])
    if MODE == "noisy" and argv != ["--version"]:
        print(NOISE, file=sys.stderr, flush=True)
    if argv == ["--version"]:
        print("1.4.0" if MODE == "v1" else "2.3.2")
    elif argv[-1] == "--help":
        print("usage: opencode " + " ".join(argv[:-1]))
        print("  --model   provider/model")
    elif argv in (["models", "--standalone"], ["models"]):
        print("corp/llm-a\ncorp/llm-b")
    elif argv[0] == "serve":
        print("server listening on http://127.0.0.1:1", flush=True)
        time.sleep(300)
    elif argv[:2] == ["mcp", "list"]:
        asked = os.environ.get("FAKE_LOG") + ".lists" if os.environ.get("FAKE_LOG") else None
        early = False
        if MODE == "slow-mcp" and asked and "--server" in argv:  # not connected yet, twice
            with open(asked, "a", encoding="utf-8") as file:
                file.write("x")
            early = os.path.getsize(asked) <= 2
        if early or MODE == "never-listed":
            print("○ askdb  pending" if MODE == "slow-mcp" else "No MCP servers configured")
        else:
            mcp_list()
    elif argv[0] == "run":
        if "--model" in argv:
            emit(type="message", modelID=argv[argv.index("--model") + 1])
        if MODE == "noisy":
            sys.exit(1)
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        if MODE == "no-tools":
            print("도구 없이 답합니다.")
        elif MODE in ("text-only", "text-only-shell"):
            def say(text):
                emit(type="text", part={"type": "text", "text": text})

            nonce = re.search(r"SELECT '([0-9a-f]+)' AS nonce", prompt)
            if MODE == "text-only-shell" and "도구를 호출하지 말고 글로만" in prompt and nonce:
                emit(type="tool_use", part={"tool": "bash"})
            elif "도구를 호출하지 말고" not in prompt:
                say("도구를 쓸 수 없습니다.")
            elif nonce:
                say(f"```sql\nSELECT '{nonce.group(1)}' AS nonce\n```")
            elif "당신이 요청한 SQL" not in prompt:
                say("<think>컬럼 확인</think>\n```sql\n" + ROWS + ";\n```")
            else:
                report = {"answer": "## 조회했습니다.\n\n```sql\nSELECT 1\n```", "sql": "",
                          "chart": {"type": "bar", "title": "금액", "x": "order_id", "y": ["amount"]}}
                say("```json\n" + json.dumps(report, ensure_ascii=False) + "\n```")
        elif MODE == "hang":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
            log(pids=[os.getpid(), child.pid])
            time.sleep(300)
        elif MODE == "other-tool":
            emit(type="tool_use", part={"tool": "bash"})
            time.sleep(300)
        else:
            asyncio.run(work(prompt))
    else:
        sys.exit(2)


main(sys.argv[1:])
