"""A stand-in for Claude Code. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

It reads the arguments askdb gave, starts the MCP server named in the `--mcp-config` file, talks to it
and prints events shaped as the vendor documents them. No real program was ever asked anything.
FAKE_LOGIN is the sign-in `auth status` reports: "plan" (default), "org", "api_key", "cloud", "none".
With `--session-id`/`--resume` it keeps <home>/projects/<escaped cwd>/<id>.jsonl, home being CLAUDE_CONFIG_DIR
or FAKE_HOME. FAKE_MODE=resume-fails, resume-no-init, resume-extra-tool act only on a `--resume` run;
no-resume-help leaves the two flags out of `--help`.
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
FLAGS = ("--print --output-format --verbose --strict-mcp-config --mcp-config --tools --disallowedTools "
         "--allowedTools --permission-mode --permission-prompts --disable-slash-commands --no-session-persistence "
         "--model --effort")
TOOLS = ["mcp__askdb__run_sql", "mcp__askdb__report", "mcp__askdb__read_web", "mcp__askdb__read_many",
         "mcp__askdb__find_pages", "mcp__askdb__site_search", "mcp__askdb__sitemap"]
ACCOUNT = "person@corp.example"
PERMISSION = "dontAsk"  # what the run was given with --permission-mode (main sets it)


def calls_so_far():
    path = os.environ.get("FAKE_LOG")
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


KEPT_ID = None  # the session of a run that keeps one
RESUMED = False


def session_file(ident):
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get("FAKE_HOME")
    if not home:
        return None
    return os.path.join(home, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(os.getcwd())), ident + ".jsonl")


def keep(argv, prompt):
    """Take the session flags: a new session makes its file, a resumed one must have it."""
    global KEPT_ID, RESUMED
    flag = next((f for f in ("--session-id", "--resume") if f in argv), None)
    if flag is None:
        return
    KEPT_ID, RESUMED = argv[argv.index(flag) + 1], flag == "--resume"
    path = session_file(KEPT_ID)
    if RESUMED and (MODE == "resume-fails" or path is None or not os.path.isfile(path)):
        print(f"No conversation found with session ID: {KEPT_ID}", file=sys.stderr)
        sys.exit(1)
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps({"session": KEPT_ID, "chars": len(prompt)}) + "\n")


def log(**entry):
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit(**event):
    if MODE == "new-events":  # a newer build: fields askdb has never seen on every event
        event["zz_future"] = {"nested": [1, {"deep": None}], "flag": True}
    print(json.dumps(event, ensure_ascii=False), flush=True)


def say(*content, **extra):
    if MODE == "new-events":  # a block type askdb does not know
        content = ({"type": "thinking", "thinking": "..."}, *content, {"type": "future_block", "x": 1})
    emit(type="assistant", message={"role": "assistant", "content": list(content), **extra})


def tool_result(ident, is_error, text=""):
    emit(type="user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": ident, "is_error": is_error, "content": text}]})


DENIED = "Permission to use {} has been denied."


def other_call(ident, name, outcome):
    """A call of a tool that is not askdb's. outcome: "refused" (the program's own refusal, the run goes on),
    "ran" (the tool answered; the run is then held), "none" (no result at all, held)."""
    say({"type": "tool_use", "id": ident, "name": name, "input": {}})
    if outcome == "refused":
        tool_result(ident, True, DENIED.format(name))
    else:
        if outcome == "ran":
            tool_result(ident, False, "ok")
        return True
    return False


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
             "mcp_servers": servers, "plugins": builtin, "permissionMode": PERMISSION, "cwd": os.getcwd(),
             "apiKeySource": "none"}
    if KEPT_ID:
        event["session_id"] = KEPT_ID
    if RESUMED and MODE == "resume-extra-tool":
        event["tools"] = tools + ["Bash"]
    if MODE == "api-key-source":
        event["apiKeySource"] = "ANTHROPIC_API_KEY"
    if MODE == "helper-login":  # a sign-in kept in the person's own settings (apiKeyHelper)
        event["apiKeySource"] = "apiKeyHelper"
    if MODE == "fake-builtin":
        event["plugins"] = builtin + [{"name": "mine", "path": "builtin", "source": "mine@marketplace"}]
    if MODE == "extra-tool":
        event["tools"] = tools + ["Bash"]
    if MODE == "extra-server":
        event["mcp_servers"] = servers + [{"name": "claude_ai_Drive", "status": "connected"}]
    if MODE == "plugin":
        event["plugins"] = [{"name": "mine"}]
    if MODE in ("corp-plugins", "corp-plugins-bash"):  # a work PC's own plugins and a tool server they bring (0.8.10.2)
        event["plugins"] = builtin + [{"name": "edm", "path": "/x/edm"}, {"name": "confluence", "path": "/x/confluence"}]
        event["mcp_servers"] = servers + [{"name": "plugin_confluence_wiki", "status": "connected"}]
        event["tools"] = tools + ["mcp__plugin_confluence_wiki__search"]
    if MODE == "bad-permissions":
        event["permissionMode"] = "bypassPermissions"
    if MODE == "no-tools-field":
        del event["tools"]
    if MODE != "no-init" and not (RESUMED and MODE == "resume-no-init"):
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
            if prompt.startswith("[일반 대화]") or (RESUMED and "--plain" in entry["args"]):  # a question of 일반 대화: the server must list nothing
                log(plain_tools=names)
                if MODE == "plain-tool":  # tries askdb's tool anyway, and it ran (judged by its result, 0.8.10.3)
                    say({"type": "tool_use", "id": "t", "name": "mcp__askdb__run_sql", "input": {"sql": "SELECT 1"}})
                    tool_result("t", False, "1")
                    await asyncio.sleep(300)
                if MODE == "plain-tool-refused":  # the same call, refused by the program: the answer goes on
                    say({"type": "tool_use", "id": "t", "name": "mcp__askdb__run_sql", "input": {"sql": "SELECT 1"}})
                    tool_result("t", True, "Permission to use mcp__askdb__run_sql has been denied.")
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
            if MODE == "corp-plugins-bash":  # the plugin's tool, called although it is not allowed, and it ran
                other_call("p", "mcp__plugin_confluence_wiki__search", "ran")
                await asyncio.sleep(300)
            if MODE == "uses-bash":  # a Bash call that ran
                other_call("b", "Bash", "ran")
                await asyncio.sleep(300)
            if MODE == "uses-bash-refused":  # the program refused it; the run goes on
                other_call("b", "Bash", "refused")
            if MODE == "plugin-call-refused":  # a plugin's tool of the same name as askdb's, refused; the run goes on
                other_call("x", "mcp__plugin_edm_x__run_sql", "refused")
                await call("run_sql", sql=sql)
            if MODE in ("plugin-call-ran", "plugin-call-none"):
                other_call("x", "mcp__plugin_edm_x__run_sql", "ran" if MODE == "plugin-call-ran" else "none")
                if MODE == "plugin-call-ran":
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


def rejected(argv):
    """FAKE_REJECT="--a,--b": a build that does not know those flags (commander's words).
    FAKE_REJECT_VALUE="dontAsk": a build that does not take that permission mode."""
    for flag in filter(None, os.environ.get("FAKE_REJECT", "").split(",")):
        if flag in argv:
            return f"error: unknown option '{flag}'"
    value = os.environ.get("FAKE_REJECT_VALUE")
    if value and "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == value:
        return (f"error: option '--permission-mode <mode>' argument '{value}' is invalid. "
                "Allowed choices are acceptEdits, bypassPermissions, default, plan.")
    return None


def output_format(argv):
    return argv[argv.index("--output-format") + 1] if "--output-format" in argv else "text"


def main(argv):
    global PERMISSION
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    running = argv[:1] == ["-p"]
    prompt = sys.stdin.read() if running else None
    log(cli="claude", argv=argv, cwd=os.getcwd(), prompt=prompt,
        files=sorted(os.listdir(".")) if running else [],
        passed={n: hashlib.sha256(os.environ[n].encode()).hexdigest() for n in os.environ if n.startswith(("ANTHROPIC_", "CLAUDE_CODE_OAUTH", "CLAUDE_CODE_USE_"))},
        env={name: os.environ[name] for name in os.environ if name.startswith(("CLAUDE_CODE_DISABLE", "DISABLE_"))})
    if running and "--permission-mode" in argv:
        PERMISSION = argv[argv.index("--permission-mode") + 1]
    if running and (why := rejected(argv)):
        print(why, file=sys.stderr)
        sys.exit(1)
    if running and (os.environ.get("FAKE_REJECT") or os.environ.get("FAKE_REJECT_VALUE")):
        log(reached=True, argv=argv)  # the arguments of a run the program did not refuse
    if argv == ["--version"] and MODE == "weird-version":
        print("weird")
    elif argv == ["--help"] and MODE == "help-fails":
        print("error: help is broken", file=sys.stderr)
        sys.exit(1)
    elif argv == ["auth", "status"] and MODE == "no-auth-cmd":
        print("error: unknown command 'auth'", file=sys.stderr)
        sys.exit(1)
    elif argv == ["--version"]:
        print("2.0.1 (Claude Code)" if MODE == "old" else os.environ.get("FAKE_VERSION", "2.1.345") + " (Claude Code)")
    elif argv == ["--help"]:
        # FAKE_ALIASES: the aliases `--help` quotes, comma-separated ("" names none); default the 2.1.345 text.
        named = os.environ.get("FAKE_ALIASES")
        quoted = "(e.g. 'fable', 'opus', or 'sonnet')" if named is None else (
            "(e.g. " + ", ".join(f"'{a}'" for a in named.split(",") if a) + ")" if named else "")
        print("Usage: claude [options]\n" + "\n".join(
            f"  {flag} <x>  text" for flag in FLAGS.split() + ([] if MODE == "no-resume-help" else ["--session-id", "--resume"])
            if flag != "--model" and not (MODE == "old-help" and flag == "--disable-slash-commands"))
            + "\n  --model <model>   Model for the current session. Use an\n      alias for the latest model "
              f"{quoted} or a\n      model's full name.\n  -n, --name <name>  x")
    elif argv == ["auth", "status"]:
        status()
    elif not running:
        sys.exit(2)
    elif keep(argv, prompt):
        pass  # never: `keep` only records, or ends the program
    elif MODE == "flaky" and sum(1 for c in calls_so_far() if c.get("prompt") is not None) <= int(os.environ.get("FAKE_FAILS", "1")):
        # a transient failure (FAKE_ERROR, default "Request timed out") for the first FAKE_FAILS runs, then it answers
        words = os.environ.get("FAKE_ERROR", "API Error: Request timed out.")
        init(["mcp__askdb__run_sql", "mcp__askdb__report"], [{"name": "askdb", "status": "connected"}], None)
        say({"type": "text", "text": "partial words of a try"})  # a draft the next try replaces
        say({"type": "text", "text": words}, error="unknown")
        result(words, ok=False)
        print(f"Error: {words}", file=sys.stderr)
        sys.exit(1)
    elif MODE == "empty":  # the server said nothing at all, and exited cleanly
        sys.exit(0)
    elif MODE == "network":
        say({"type": "text", "text": "API Error: Unable to connect"}, error="unknown")
        result("getaddrinfo ENOTFOUND api.anthropic.com", ok=False)
        print("Error: getaddrinfo ENOTFOUND api.anthropic.com", file=sys.stderr)
        sys.exit(1)
    elif MODE == "fail-once" and sum(1 for c in calls_so_far() if c.get("prompt") is not None) <= 1:
        sys.exit(1)  # no output, no reason
    elif MODE == "fail-always":
        sys.exit(1)
    elif MODE == "stream-broken" and output_format(argv) == "stream-json":
        print("Segmentation of the stream\nnot json at all", flush=True)
        sys.exit(1)
    elif MODE == "stream-broken" and output_format(argv) == "json" and not os.environ.get("FAKE_JSON_BROKEN"):
        text = "일반 답입니다." if prompt.startswith("[일반 대화]") else "확인했습니다."
        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text}, ensure_ascii=False))
    elif MODE == "stream-broken":
        print("일반 답입니다." if prompt.startswith("[일반 대화]") else "확인했습니다.")
    elif MODE == "helper-login" and "--restricted" in argv:  # the work PC: --restricted ignores the user settings
        init([], [{"name": "askdb", "status": "connected"}], None)
        say({"type": "text", "text": "Invalid API key · Please run /login"}, error="authentication_failed")
        emit(type="result", subtype="success", is_error=True, result="Invalid API key · Please run /login")
        sys.exit(1)
    elif MODE == "signed-out":
        say({"type": "text", "text": "Invalid API key · Please run /login"}, error="authentication_failed")
        result("Invalid API key · Please run /login", ok=False)
        sys.exit(1)
    elif MODE == "rate-limit":
        emit(type="system", subtype="api_retry", error="rate_limit")
        result("Claude AI usage limit reached", ok=False)
        sys.exit(1)
    elif MODE == "model-not-found":  # a model the account does not have (the vendor's wording, as 2.1.345 words it)
        model = argv[argv.index("--model") + 1] if "--model" in argv else "default"
        say({"type": "text", "text": f"There's an issue with the selected model ({model}). It may not exist or you may not have access to it."},
            error="model_not_found")
        result(f"There's an issue with the selected model ({model}). It may not exist or you may not have access to it.", ok=False)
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
        if MODE in ("user-hook", "managed-hook"):  # a SessionStart hook: the person's runs unless the layer turns hooks off
            layer = {}
            if "--settings" in argv:
                with open(argv[argv.index("--settings") + 1], encoding="utf-8") as file:
                    layer = json.load(file)
            if MODE == "managed-hook" or not layer.get("disableAllHooks"):
                emit(type="system", subtype="hook_response", hook_name="SessionStart:startup", output="", exit_code=0)
        if MODE == "new-events":
            emit(type="rate_limit_event", rate_limit_info={"status": "allowed", "resetsAt": 1})
            emit(type="stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "x"}})
        if MODE == "noisy-stderr":
            print("[debug] loading plugins\n(node:1234) [DEP0040] DeprecationWarning: punycode is deprecated\n"
                  "    at Object.<anonymous> (/x/y.js:1:2)", file=sys.stderr, flush=True)
            print("starting up...\n[telemetry off]", flush=True)
        asyncio.run(work(prompt, config, model))
        if MODE == "nonzero-valid":
            sys.exit(1)


main(sys.argv[1:])
