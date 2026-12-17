"""A stand-in for the Codex CLI. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

It reads the arguments askdb gave, starts the MCP server named in the `-c mcp_servers...` settings, talks
to it and prints JSON lines shaped as the vendor documents them. No real program was ever asked anything.
FAKE_LOGIN is the sign-in `login status` reports: "plan" (default), "api_key", "none".
An `exec` without `--ephemeral`, and `exec resume <id>`, keep <home>/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl,
home being CODEX_HOME or FAKE_HOME. FAKE_MODE=resume-fails, resume-no-init (no `thread.started`),
resume-extra-tool act only on a resumed run; no-resume-help leaves a flag out of `exec resume --help`.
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
import uuid

MODE = os.environ.get("FAKE_MODE", "ok")
FLAGS = ("--config --disable --enable --model --sandbox --cd --json --ephemeral --skip-git-repo-check "
         "--ignore-user-config --ignore-rules --strict-config")
FEATURES = ("shell_tool", "unified_exec", "view_image", "apps", "plugins", "hooks", "multi_agent", "memories",
            "something_new")


RESUMED = False


def home():
    return os.environ.get("CODEX_HOME") or os.environ.get("FAKE_HOME")


def rollout(ident):
    """The file of the session, or None."""
    for root, _, names in os.walk(os.path.join(home() or "", "sessions")) if home() else ():
        for name in names:
            if name.startswith("rollout-") and name.endswith(f"-{ident}.jsonl"):
                return os.path.join(root, name)
    return None


def keep(argv, prompt):
    """The id of the session this run keeps (None for `--ephemeral`), its file written or appended to."""
    if RESUMED:
        ident = argv[2]
        path = rollout(ident)
        if MODE == "resume-fails" or path is None:
            print(f"Error: session not found: {ident}", file=sys.stderr)
            sys.exit(1)
    elif "--ephemeral" in argv:
        return None
    else:
        ident = str(uuid.uuid4())
        path = None
        if home():
            now = time.localtime()
            folder = os.path.join(home(), "sessions", time.strftime("%Y", now), time.strftime("%m", now), time.strftime("%d", now))
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S', now)}-{ident}.jsonl")
    if path:
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps({"session": ident, "chars": len(prompt)}) + "\n")
    return ident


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
            listed = await session.list_tools()
            if prompt.startswith("[일반 대화]") or (RESUMED and "--plain" in config["mcp_servers.askdb.args"]):  # a question of 일반 대화: the server must list nothing
                log(plain_tools=[tool.name for tool in listed.tools], enabled=config.get("mcp_servers.askdb.enabled_tools"))
                item("agent_message", text="일반 답입니다.")
                return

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
            if MODE == "lists-resources":
                item("mcp_tool_call", "started", server="codex", tool="list_mcp_resources")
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


def stand_in(argv, config):
    """The request of a run, in the shape codex-cli 0.174.0-alpha.17 sends it to a provider (design §14),
    then the outputs of the calls the reply asks for."""
    def function(name):
        return {"type": "function", "name": name, "description": "", "strict": False, "parameters": {}}

    readers = [function(n) for n in ("list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource",
                                     "request_user_input")]
    ours = {"type": "namespace", "name": "mcp__askdb", "description": "", "tools": [function("run_sql"), function("report"),
                                                                          *(function(n) for n in ("read_web", "read_many", "find_pages", "site_search", "sitemap"))]}
    extra = {"offers-exec": [{"type": "custom", "name": "exec", "description": ""}],
             "offers-tool-search": [{"type": "tool_search", "execution": "client"}],
             "offers-web": [{"type": "web_search"}],
             "offers-agent": [{"type": "namespace", "name": "collaboration", "tools": [function("spawn_agent")]}]}
    tools = [{"type": "namespace", "name": "functions", "description": "", "tools": readers}, ours,
             *extra.get("offers-exec" if RESUMED and MODE == "resume-extra-tool" else MODE, [])]
    body = {"model": "m", "stream": True, "input": [
        {"type": "additional_tools", "role": "developer", "tools": tools},
        {"type": "message", "role": "user", "content": []}]}
    url = config["model_providers.askdbcheck.base_url"] + "/responses"
    headers = {"content-type": "application/json", "originator": "codex_exec"}
    if MODE == "sends-key":
        headers["authorization"] = "Bearer made-up"

    def post():
        request = urllib.request.Request(url, json.dumps(body).encode(), headers)
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10).read().decode()

    calls = [json.loads(line[6:])["item"] for line in post().splitlines()
             if line.startswith("data: ") and "function_call" in line]
    empty = {"list_mcp_resources": {"resources": []}, "list_mcp_resource_templates": {"resourceTemplates": []}}
    if MODE == "has-resources":
        empty["list_mcp_resources"] = {"resources": [{"server": "mine", "uri": "file:///x"}]}
    body["input"] += calls
    body["input"] += [{"type": "function_call_output", "call_id": c["call_id"], "output": json.dumps(empty[c["name"]])}
                      for c in calls]
    post()


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    global RESUMED
    RESUMED = argv[:2] == ["exec", "resume"] and argv[2:] != ["--help"]
    running = argv[:2] == ["exec", "--json"] or RESUMED
    if RESUMED and ({"--sandbox", "--cd"} & set(argv)):
        print("error: unexpected argument for 'exec resume'", file=sys.stderr)
        sys.exit(2)
    prompt = sys.stdin.read() if running else None
    if running and not RESUMED:
        os.chdir(argv[argv.index("--cd") + 1])
    checking = running and any("askdbcheck" in a for a in argv)  # the run that reaches no model
    log(cli="codex", argv=argv, cwd=os.getcwd(), prompt=None if checking else prompt,
        files=sorted(os.listdir(".")) if running else [],
        passed={n: hashlib.sha256(os.environ[n].encode()).hexdigest() for n in os.environ if n.startswith(("OPENAI_", "CODEX_"))}, **({"checking": True} if checking else {}))
    if argv == ["--version"]:
        print("codex-cli 0.100.0" if MODE == "old" else "codex-cli " + os.environ.get("FAKE_VERSION", "0.174.0-alpha.17"))
    elif argv == ["exec", "--help"]:
        print("Usage: codex exec [OPTIONS]\n" + "\n".join(
            f"      {flag} <X>" for flag in FLAGS.split() if not (MODE == "old-help" and flag == "--ignore-user-config")))
    elif argv == ["exec", "resume", "--help"]:
        print("Usage: codex exec resume [OPTIONS] [SESSION_ID] [PROMPT]\n" + "\n".join(
            f"      {flag} <X>" for flag in FLAGS.split() if flag not in ("--sandbox", "--cd")
            and not (MODE == "no-resume-help" and flag == "--strict-config")))
    elif argv == ["features", "list"]:
        for name in FEATURES:
            if not (MODE == "no-shell-switch" and name == "shell_tool"):
                print(f"{name:<24}stable             true")
    elif argv == ["debug", "models"]:
        print("nothing" if MODE == "bad-catalog" else json.dumps({"models": [
            {"slug": "m", "tool_mode": "code_mode_only", "multi_agent_version": "v2",
             "apply_patch_tool_type": "freeform", "experimental_supported_tools": ["clock"],
             "supports_search_tool": True}]}))
    elif argv == ["login", "status"]:
        kind = os.environ.get("FAKE_LOGIN", "plan")
        print({"plan": "Logged in using ChatGPT", "api_key": "Logged in using an API key - sk-proj-***ABCD",
               "none": "Not logged in"}[kind], file=sys.stderr)
        sys.exit(1 if kind == "none" else 0)
    elif not running:
        sys.exit(2)
    elif "model_providers.askdbcheck.base_url" in settings(argv):
        ident = keep(argv, prompt)
        if ident and not (RESUMED and MODE == "resume-no-init"):
            emit(type="thread.started", thread_id=ident)
        config = settings(argv)
        with open(config["model_catalog_json"], encoding="utf-8") as file:
            assert "tool_mode" not in json.load(file)["models"][0]
        if MODE != "no-request":
            stand_in(argv, config)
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
        ident = keep(argv, prompt)
        if ident:
            emit(type="thread.started", thread_id=ident)
        item("agent_message", text="도구 없이 답합니다.")
        emit(type="turn.completed", usage={})
    else:
        config = settings(argv)
        ident = keep(argv, prompt)
        if not (RESUMED and MODE == "resume-no-init"):
            emit(type="thread.started", thread_id=ident or "t")
        emit(type="turn.started")
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        asyncio.run(work(prompt, config))
        emit(type="turn.completed", usage={})


main(sys.argv[1:])
