"""A stand-in for Claude Code. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

It reads the arguments askdb gave, starts the MCP server named in the `--mcp-config` file, talks to it
and prints events shaped as the vendor documents them. No real program was ever asked anything.
FAKE_LOGIN is the sign-in `auth status` reports: "plan" (default), "org", "api_key", "cloud", "none".
"""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

MODE = os.environ.get("FAKE_MODE", "ok")
FLAGS = ("--print --output-format --verbose --restricted --strict-mcp-config --mcp-config --tools --disallowedTools "
         "--allowedTools --permission-mode --permission-prompts --disable-slash-commands --no-session-persistence "
         "--model --effort")
TOOLS = ["mcp__askdb__run_sql", "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many",
         "mcp__askdb__find_pages", "mcp__askdb__site_search", "mcp__askdb__sitemap"]
ACCOUNT = "person@corp.example"


def log(**entry):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit(**event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def say(*content, **extra):
    emit(type="assistant", message={"role": "assistant", "content": list(content), **extra})


def result(text="", ok=True):
    emit(type="result", subtype="success" if ok else "error_during_execution", is_error=not ok, result=text,
         permission_denials=[])


def status():
    kind = os.environ.get("FAKE_LOGIN", "plan")
    if kind == "none":
        print(json.dumps({"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"}))
        sys.exit(1)
    print(json.dumps({"loggedIn": True, "email": ACCOUNT, "orgName": "Corp",
                      "authMethod": "api_key" if kind == "api_key" else "claude.ai",
                      "apiProvider": "bedrock" if kind == "cloud" else "firstParty",
                      "subscriptionType": {"plan": "max", "org": "team"}.get(kind)}, indent=2))


def init(tools, servers, model):
    # 2.1.345 lists its built-in plugins in every run (seen with the real program, signed out)
    builtin = [{"name": n, "path": "builtin", "source": f"{n}@builtin"} for n in ("cc-plugin-agents-md", "cc-plugin-privacy")]
    event = {"type": "system", "subtype": "init", "model": model or "claude-fake-1", "tools": tools,
             "mcp_servers": servers, "plugins": builtin, "permissionMode": "dontAsk", "cwd": os.getcwd(),
             "apiKeySource": "none"}
    if MODE == "api-key-source":
        event["apiKeySource"] = "ANTHROPIC_API_KEY"
    if MODE == "fake-builtin":
        event["plugins"] = builtin + [{"name": "mine", "path": "builtin", "source": "mine@marketplace"}]
    if MODE == "extra-tool":
        event["tools"] = tools + ["Bash"]
    if MODE == "extra-server":
        event["mcp_servers"] = servers + [{"name": "claude_ai_Drive", "status": "connected"}]
    if MODE == "plugin":
        event["plugins"] = [{"name": "mine"}]
    if MODE == "bad-permissions":
        event["permissionMode"] = "bypassPermissions"
    if MODE == "no-tools-field":
        del event["tools"]
    if MODE != "no-init":
        emit(**event)


async def work(prompt, config, model):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    entry = config["mcpServers"]["askdb"]
    server = StdioServerParameters(command=entry["command"], args=entry["args"], env=dict(os.environ))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = [f"mcp__askdb__{tool.name}" for tool in (await session.list_tools()).tools]
            init(names + ["EndConversation"], [{"name": "askdb", "status": "connected"}], model)
            if prompt.startswith("[일반 대화]"):  # a question of 일반 대화: the server must list nothing
                log(plain_tools=names)
                if MODE == "plain-tool":  # tries askdb's tool anyway
                    say({"type": "tool_use", "id": "t", "name": "mcp__askdb__run_sql", "input": {"sql": "SELECT 1"}})
                    await asyncio.sleep(300)
                say({"type": "text", "text": "일반 답입니다."})
                result("일반 답입니다.")
                return

            async def call(name, **args):
                if MODE != "silent-events":
                    say({"type": "tool_use", "id": "t", "name": f"mcp__askdb__{name}", "input": args})
                reply = await session.call_tool(name, args)
                return reply.is_error

            if MODE == "final-only":
                say({"type": "text", "text": "요약입니다."})
                result("요약입니다.")
                return
            nonce = re.search(r"SELECT '([0-9a-f]+)' AS nonce", prompt)
            sql = f"SELECT '{nonce.group(1)}' AS nonce" if nonce else "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"
            await call("run_sql", sql=sql)
            answer = "확인했습니다."
            if MODE == "uses-bash":
                say({"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "ls"}})
                await asyncio.sleep(300)
            if MODE == "web-search":
                say({"type": "server_tool_use", "id": "w", "name": "web_search", "input": {}})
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
            result(answer)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    running = argv[:1] == ["-p"]
    prompt = sys.stdin.read() if running else None
    log(cli="claude", argv=argv, cwd=os.getcwd(), prompt=prompt,
        files=sorted(os.listdir(".")) if running else [],
        passed={n: hashlib.sha256(os.environ[n].encode()).hexdigest() for n in os.environ if n.startswith(("ANTHROPIC_", "CLAUDE_CODE_OAUTH", "CLAUDE_CODE_USE_"))},
        env={name: os.environ[name] for name in os.environ if name.startswith(("CLAUDE_CODE_DISABLE", "DISABLE_"))})
    if argv == ["--version"]:
        print("2.0.1 (Claude Code)" if MODE == "old" else os.environ.get("FAKE_VERSION", "2.1.345") + " (Claude Code)")
    elif argv == ["--help"]:
        print("Usage: claude [options]\n" + "\n".join(
            f"  {flag} <x>  text" for flag in FLAGS.split() if flag != "--model" and not (MODE == "old-help" and flag == "--restricted"))
            + "\n  --model <model>   Model for the current session. Use an\n      alias for the latest model (e.g.\n"
              "      'fable', 'opus', or 'sonnet') or a\n      model's full name.\n  -n, --name <name>  x")
    elif argv == ["auth", "status"]:
        status()
    elif not running:
        sys.exit(2)
    elif MODE == "signed-out":
        say({"type": "text", "text": "Invalid API key · Please run /login"}, error="authentication_failed")
        result("Invalid API key · Please run /login", ok=False)
        sys.exit(1)
    elif MODE == "rate-limit":
        emit(type="system", subtype="api_retry", error="rate_limit")
        result("Claude AI usage limit reached", ok=False)
        sys.exit(1)
    elif MODE == "signed-out-real":  # what 2.1.345 printed signed out (seen on a Mac, nothing sent)
        init([], [{"name": "askdb", "status": "connected"}], None)
        say({"type": "text", "text": "Not logged in · Please run /login"}, error="authentication_failed")
        emit(type="result", subtype="success", is_error=True, result="Not logged in · Please run /login",
             api_error="no_credential")
        sys.exit(1)
    elif MODE == "retry-then-slow":  # a retry that worked, then a model that writes for a while
        emit(type="system", subtype="api_retry", error="overloaded_error")
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        with open(argv[argv.index("--mcp-config") + 1], encoding="utf-8") as file:
            config = json.load(file)
        asyncio.run(work(prompt, config, None))
    elif MODE == "garbage":
        print("not json\n[1]\n{}\n", flush=True)
        sys.exit(1)
    elif MODE == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        log(pids=[os.getpid(), child.pid])
        time.sleep(300)
    elif MODE == "not-connected":
        init([], [{"name": "askdb", "status": "failed"}], None)
        result("도구 없이 답합니다.")
    else:
        with open(argv[argv.index("--mcp-config") + 1], encoding="utf-8") as file:
            config = json.load(file)
        model = argv[argv.index("--model") + 1] if "--model" in argv else None
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        asyncio.run(work(prompt, config, model))


main(sys.argv[1:])
