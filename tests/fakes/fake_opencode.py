"""A stand-in for the OpenCode CLI. FAKE_MODE picks the behaviour; FAKE_LOG records calls.

FAKE_DELAY is the number of seconds a `run` waits before it answers.
FAKE_CATALOG answers `api --standalone GET /api/model[/default]`: "variants", "novariants", "404", or a JSON
text of its own; unset, `api` fails as an OpenCode without it would. FAKE_GRAND logs a grandchild
(`sleep`) that `serve` and `run` start, for the tests that look for what a stop leaves behind.
A `run` names a session (`sessionID` in its events) when it got `--session`/`--continue` or FAKE_SESSIONS is
set; sessions are remembered under FAKE_HOME/opencode. FAKE_MODE=resume-fails, resume-no-init (no `sessionID`),
resume-extra-tool act only on a continued run; no-resume-help leaves the two flags out of `run --help`.
FAKE_PIDS names a file that gets "<role> <pid>" of every `serve` and `run`.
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
import uuid

MODE = os.environ.get("FAKE_MODE", "ok")
NOISE = "https://llm.corp.example/v1 10.1.2.3 sk-abc123def456ghi789jkl012mno"
ROWS = "SELECT order_id, amount FROM model.shop__orders ORDER BY 1"


def log(**entry):
    path = os.environ.get("FAKE_LOG")
    if not path:
        return
    with open(path + ".lock", "a+b") as held:
        if os.name == "nt":  # an append is not atomic there, and two of these often run at once
            import msvcrt

            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_LOCK, 1)
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if os.name == "nt":
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)


SESSION = None  # the session of this run, named in its events
RESUMED = False


def note_pid(role):
    if os.environ.get("FAKE_PIDS"):
        with open(os.environ["FAKE_PIDS"], "a", encoding="utf-8") as file:
            file.write(f"{role} {os.getpid()}\n")


def keep(asked, cont):
    """Take or make the session of a `run`; a continued one must be known when FAKE_HOME is set."""
    global SESSION, RESUMED
    RESUMED = bool(asked or cont)
    if not (RESUMED or os.environ.get("FAKE_SESSIONS")):
        return
    folder = os.path.join(os.environ["FAKE_HOME"], "opencode") if os.environ.get("FAKE_HOME") else None
    known = sorted(os.listdir(folder), key=lambda n: os.path.getmtime(os.path.join(folder, n))) \
        if folder and os.path.isdir(folder) else []
    ident = asked or (known[-1] if cont and known else None)
    if RESUMED and (MODE == "resume-fails" or (folder and ident not in known)):
        emit(type="error", error={"type": "session.not-found", "message": f"Session not found: {ident}"})
        sys.exit(1)
    ident = ident or "ses_" + uuid.uuid4().hex
    if folder:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ident), "a", encoding="utf-8") as file:
            file.write("turn\n")
    if not (RESUMED and MODE == "resume-no-init"):
        SESSION = ident


def emit(**event):
    if SESSION:
        event["sessionID"] = SESSION
    print(json.dumps(event), flush=True)


SECRET = "sk-catalog-secret-0123456789abcdef"


def model_item(provider, name, variants, enabled=True, tools=True):
    return {"providerID": provider, "id": name, "name": f"Model {name}", "enabled": enabled, "status": "active",
            "capabilities": {"tools": tools}, "variants": [{"id": v, "settings": {"reasoningEffort": v}}
                                                          for v in variants],
            "settings": {"baseURL": "https://llm.corp.example/v1", "apiKey": SECRET}}


def catalog_items(kind):
    levels = [] if kind == "novariants" else ["low", "medium", "high"]
    return [model_item("corp", "llm-a", levels), model_item("corp", "llm-b", [] if kind != "variants" else ["low"]),
            model_item("opencode", "free", ["low"]), model_item("corp", "off", levels, enabled=False)]


def direct_provider():
    """The `askdb-direct` provider block of askdb's layer, if there is one."""
    return ((layer() or {}).get("providers") or {}).get("askdb-direct")


def direct_info():
    """What the log says of the direct connection: the provider block (it holds no key) and whether the
    environment carries the key, never its value."""
    provider = direct_provider()
    if not provider:
        return {}
    return {"direct": provider, "key_set": bool(os.environ.get("ASKDB_DIRECT_KEY")),
            "ca": os.environ.get("NODE_EXTRA_CA_CERTS")}


def known_variants(model):
    """What the catalog lists for `model`, for a `#variant` to be checked against."""
    provider = direct_provider()
    if model.startswith("askdb-direct/") and provider:  # the levels the provider block declares
        found = provider["models"].get(model.split("/", 1)[1])
        return [v["id"] for v in found["variants"]] if found else []
    kind = os.environ.get("FAKE_CATALOG", "")
    if kind in ("variants", "novariants"):
        for item in catalog_items(kind):
            if f"{item['providerID']}/{item['id']}" == model:
                return [v["id"] for v in item["variants"]]
    elif kind.startswith("{"):
        for item in json.loads(kind)["data"]:
            if f"{item['providerID']}/{item['id']}" == model:
                return [v["id"] for v in item["variants"]]
    return ["low", "medium", "high"]


def api(path):
    kind = os.environ.get("FAKE_CATALOG")
    if not kind:
        sys.exit(2)
    if kind == "404":
        print("HTTP 404 Not Found")
    elif kind.startswith("{"):
        data = json.loads(kind)
        print(json.dumps({"data": data["data"][0]} if path.endswith("/default") else data))
    else:
        items = catalog_items(kind)
        print(json.dumps({"data": items[0] if path.endswith("/default") else items}, indent=2))


def grandchild(role):
    """A process of the same group, as the tool servers of the real program are."""
    if os.environ.get("FAKE_GRAND"):
        child = subprocess.Popen(["sleep", "60"])
        log(grand=child.pid, role=role)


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


def wiki_reply(prompt):
    """Canned answers to the three prompts of a wiki build and the two of "AI에게 시키기"."""
    if prompt.startswith("askdb 위키 작업(고치기)"):
        return "요약: 표로 바꿨습니다.\n===\n| 항목 | 값 |\n| --- | --- |\n| 환불 | 제외 |\n"
    if prompt.startswith("askdb 위키 작업(새 문서)"):
        return "제목: 환불 규칙\n요약: 환불 기준을 정리했다.\n===\n환불은 매출에서 제외한다 [1].\n"
    if prompt.startswith("askdb 위키 작업(쓰기)"):
        return "결제가 끝난 주문 금액의 합이다 [1]. 환불은 제외한다 [2]."
    if prompt.startswith("askdb 위키 작업(검증)"):
        return "통과"
    return ("요약: 지표를 정한 문서다.\n---\n종류: 용어\n이름: 매출\n내용: 결제 완료 주문 금액의 합이다.\n"
            "근거: 매출은 결제 완료(status = paid) 주문 금액의 합이다.\n")


SCOUTS = ("SELECT count(*) AS n FROM model.shop__orders", "SELECT min(amount), max(amount) FROM model.shop__orders")


async def analyst(session, call, prompt):
    """FAKE_MODE=analyst: a model that does what the prompt asks, one model turn per step, each turn taking
    FAKE_TURN seconds (the model's own time). It reads `agents.root` unless the prompt already carries it,
    scouts twice, runs the final SQL and reports, then writes a closing message as real CLIs do. When
    `run_sql` takes `more`, the scouting and the final query go in one call. Each turn is logged."""
    turn = float(os.environ.get("FAKE_TURN") or 0)
    tools = {t.name: t for t in (await session.list_tools()).tools}
    batch = "more" in (tools["run_sql"].input_schema.get("properties") or {})
    steps = [] if "[데이터 구조]" in prompt else [("run_sql", {"sql": "SELECT * FROM agents.root ORDER BY ord"})]
    if batch:
        steps.append(("run_sql", {"sql": SCOUTS[0], "more": [SCOUTS[1], ROWS]}))
    else:
        steps += [("run_sql", {"sql": s}) for s in (*SCOUTS, ROWS)]
    budget_hit = False
    for name, args in steps:
        time.sleep(turn)
        log(turn=name)
        if await call(name, **args):
            budget_hit = True
            break
    time.sleep(turn)
    log(turn="report")
    await call("report", answer="환불 금액은 350입니다." + (" (한도)" if budget_hit else ""), sql=ROWS,
               chart={"type": "bar", "title": "금액", "x": "order_id", "y": ["amount"]})
    time.sleep(turn)  # the closing message after the report
    log(turn="closing")
    emit(type="text", part={"type": "text", "text": "끝났습니다."})


async def work(prompt):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    command = layer()["mcp"]["servers"]["askdb"]["command"]
    server = StdioServerParameters(command=command[0], args=command[1:], env=dict(os.environ))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if prompt.startswith(("[일반 대화]", "[예약 메일 요약]")) or (RESUMED and "--plain" in command):  # a question of 일반 대화: the server must list nothing
                names = [tool.name for tool in (await session.list_tools()).tools]
                log(plain_tools=names, permissions=layer()["permissions"])
                if prompt.startswith("[예약 메일 요약]"):
                    answer = "세 시까지 회신 [M1]" if "세 시까지 검토" in prompt else "근거가 없습니다."
                    emit(type="text", part={"type": "text", "text": answer})
                    return
                if MODE == "plain-tool":
                    emit(type="tool_use", part={"tool": "askdb_run_sql"})
                    time.sleep(300)
                emit(type="text", part={"type": "text", "text": "<think>생각</think>일반 답입니다."})
                return

            async def call(name, **args):
                if MODE != "silent-events":
                    emit(type="tool_use", part={"tool": f"askdb_{name}"})
                reply = await session.call_tool(name, args)
                return reply.is_error

            if MODE == "analyst" and "SELECT '" not in prompt:
                await analyst(session, call, prompt)
                return
            nonce = re.search(r"SELECT '([0-9a-f]+)' AS nonce", prompt)
            sql = f"SELECT '{nonce.group(1)}' AS nonce" if nonce else "SELECT 1"
            if MODE != "wiki":
                await call("run_sql", sql=sql)
            answer, report = "확인했습니다.", {}
            if MODE == "wiki":
                assert not await call("report", answer=wiki_reply(prompt))
                return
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
            if MODE == "text-art" and not nonce:  # draws in characters first; draws a ```diagram when asked again
                if "글자로 그린 그림을 다이어그램" in prompt:
                    answer = "구조입니다.\n\n```diagram\n[화면]\nweb: 웹 화면\n[서버]\napi: 주문 API\nweb -> api\n```"
                else:
                    answer = "구조입니다.\n\n```\n┌──────┐\n│ 웹   │\n└──┬───┘\n   ▼\n┌──────┐\n│ API  │\n└──────┘\n```"
            if MODE == "bad-report":
                assert await call("report", answer=answer, sql="SELECT nope")
            assert not await call("report", answer=answer, sql=sql, **report)


def main(argv):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    prompt, files, pictures = None, [], []
    given = list(argv)
    asked, cont = None, False
    if argv[0] == "run" and argv[-1] != "--help":
        if "--session" in argv:
            at = argv.index("--session")
            asked, argv = argv[at + 1], argv[:at] + argv[at + 2:]
        if "--continue" in argv:
            cont, argv = True, [a for a in argv if a != "--continue"]
    while "--file" in argv:  # the pictures of a question: what they are is logged, not their bytes
        at = argv.index("--file")
        with open(argv[at + 1], "rb") as file:
            data = file.read()
        pictures.append({"path": argv[at + 1], "size": len(data), "head": data[:4].hex()})
        argv = argv[:at] + argv[at + 2:]
    if argv[0] == "run" and argv[-1] != "--help":  # the prompt is the last argument, or comes on stdin
        files = sorted(os.listdir("."))
        rest = argv[argv.index("--model") + 2:] if "--model" in argv else argv[argv.index("json") + 1:]
        prompt = rest[0] if rest else sys.stdin.read()
    log(argv=given, cwd=os.getcwd(), config=os.environ.get("OPENCODE_CONFIG"), files=files, prompt=prompt,
        **({"pictures": pictures} if pictures else {}),
        no_proxy=[os.environ.get("NO_PROXY"), os.environ.get("no_proxy")], **direct_info())
    if MODE == "noisy" and argv != ["--version"]:
        print(NOISE, file=sys.stderr, flush=True)
    if argv == ["--version"]:
        print("1.4.0" if MODE == "v1" else os.environ.get("FAKE_VERSION", "2.3.2"))
    elif argv[-1] == "--help":
        print("usage: opencode " + " ".join(argv[:-1]))
        print("  --model   provider/model")
        if argv[0] == "run" and MODE != "no-resume-help":
            print("  --session   session id to continue\n  --continue  continue the last session")
    elif argv in (["models", "--standalone"], ["models"]):
        print("corp/llm-a\ncorp/llm-b")
    elif argv[:3] == ["api", "--standalone", "GET"]:
        api(argv[3])
    elif argv[0] == "serve":
        note_pid("serve")
        grandchild("serve")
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
        note_pid("run")
        keep(asked, cont)
        if RESUMED and MODE == "resume-extra-tool":
            emit(type="tool_use", part={"tool": "bash"})
            time.sleep(300)
        if "--model" in argv:
            model, _, variant = argv[argv.index("--model") + 1].partition("#")
            provider = direct_provider()
            if model.startswith("askdb-direct/") and (not provider or model.split("/", 1)[1] not in provider["models"]):
                emit(type="error", error={"type": "provider.no-route", "message": f"Model not found: {model}"})
                return
            if variant and variant not in known_variants(model):  # no request is sent, and the exit code is 0
                emit(type="error", error={"type": "provider.no-route",
                                          "message": f"Variant unavailable for {model}: {variant}"})
                return
            emit(type="message", modelID=model)
            if model in os.environ.get("FAKE_BROKEN", "").split(","):
                emit(type="error", error={"type": "provider.auth", "message": "no access to this model"})
                sys.exit(1)
        grandchild("run")
        if MODE == "noisy":
            sys.exit(1)
        time.sleep(float(os.environ.get("FAKE_DELAY") or 0))
        if MODE == "wiki" and prompt.rstrip().endswith("글로만 답하세요."):  # a model without tools
            emit(type="text", part={"type": "text", "text": "<think>x</think>" + wiki_reply(prompt)})
        elif MODE == "no-tools":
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
        elif MODE == "flaky" and "질문:" in prompt and sum(
                1 for line in open(os.environ["FAKE_LOG"], encoding="utf-8")
                if '"prompt": "' in line and "질문:" in json.loads(line)["prompt"]) <= int(os.environ.get("FAKE_FAILS", "1")):
            # a transient failure (FAKE_ERROR) for the first FAKE_FAILS question runs, then it answers
            emit(type="error", error={"type": "provider.api", "message": os.environ.get("FAKE_ERROR", "Request timed out")})
            sys.exit(1)
        elif MODE == "error-hang":  # says what went wrong and does not end
            emit(type="error", error={"type": "provider.api", "message": "upstream 504"})
            time.sleep(300)
        elif MODE == "other-tool":
            emit(type="tool_use", part={"tool": "bash"})
            time.sleep(300)
        else:
            asyncio.run(work(prompt))
    else:
        sys.exit(2)


main(sys.argv[1:])
