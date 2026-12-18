# askdb: vendor app CLIs as connections (Claude Code, Codex, Antigravity)

Research and design only. No product code was changed. Date: 2026-12-13.
Code read (read-only): `askdb/backends.py`, `askdb/cli_opencode.py`, `askdb/mcp_server.py`, `askdb/osdep.py`,
`askdb/direct.py`, `askdb/static/settings.js`, `tests/fakes/fake_opencode.py`.

How to read the confidence marks:

- **[help]** seen in `--help` of the tool installed on this Mac (claude 2.1.345, codex-cli 0.174.0-alpha.17).
- **[doc]** stated in the vendor's current documentation or terms (link given).
- **[unconfirmed]** not established. Nothing was run against a model, nothing was logged in, so every
  *behaviour* below (as opposed to a flag's existence) is unverified until the live checks in section 9.

---

## 0. Verdict

| | Offer? | Lock-down per run without touching the user's config | Verifiable like OpenCode (proof/violation) | Terms for a sold third-party product |
|---|---|---|---|---|
| **Claude Code** | **Yes, first** | Yes, by flags [help] | Yes, and stronger: the run announces its tool list and MCP servers [doc] | Permitted with written conditions [doc]; get Anthropic's confirmation before selling |
| **Codex** | **Yes, second** | Probably, by flags and `-c` overrides [help]; some switches unverified | Yes: JSONL item types + the same behaviour test | No clause found either way; docs steer programmatic use to API keys [doc]; ask OpenAI |
| **Antigravity** | **No, not in this release** | **No**: permissions and the user's MCP servers live only in the user's global files [doc] | The test would run, and is expected to fail (file reads cannot be switched off per run) | Headless use is permitted [doc], but "raw model proxy" use is banned and consumer plans are personal |

Say plainly: **Antigravity should not be offered now.** It cannot be locked down per run by documented means, and
its headless default mode runs commands and reads files outside the workspace on its own. For Google models,
offer the existing 직접 연결 with a Gemini API key or a Vertex endpoint instead. Details in section 3.

---

## 1. Claude Code (`claude`)

### 1.1 Facts

| Topic | Finding |
|---|---|
| Non-interactive | `claude -p` [help][doc]. Exit 0 on success; failures inside the run are printed as the result on stdout [doc]. |
| Structured output | `--output-format stream-json --verbose` gives one JSON object per line [doc]. First event `system/init` "reports session metadata including the model, tools, MCP servers, and loaded plugins" [doc]. Final `result` event carries the text and `permission_denials` [doc]. `system/api_retry` carries an error category (`authentication_failed`, `rate_limit`, `billing_error`, ...) [doc]. |
| Prompt on stdin | "Non-interactive mode reads stdin", capped at 10 MB [doc]. |
| MCP for one run | `--mcp-config <file-or-json>` + `--strict-mcp-config` ("Only use MCP servers from --mcp-config, ignoring all other MCP configurations") [help]. With `-p` it waits for the servers up to `MCP_TIMEOUT` (30 s) before the first turn (v2.1.221+) [doc]. Nothing is written to the user's files. |
| No built-in tools | `--tools ""` = none [help]. "The flag doesn't affect MCP tools" [doc]. `EndConversation` may remain while MCP tools exist [doc] (harmless; whitelist it). `--disallowedTools` with a bare name "removes the matching tools from Claude's context" [doc] (belt and braces). |
| Permissions | `--permission-mode dontAsk` denies every call that would prompt; `--permission-prompts none` (v2.1.259+) [doc]. `--allowedTools "mcp__askdb__run_sql" "mcp__askdb__report"` lets only those run without a prompt. |
| Isolation, login kept | (0.8.10.1: not used: it drops a login kept in user settings, seen on a work PC) `--restricted` (v2.1.248+): removes command/code tools and WebFetch, "ignores user, project and local settings files (managed settings and --settings still apply)" [help]. `--safe-mode`: disables CLAUDE.md, skills, plugins, hooks, MCP servers, custom commands/agents; "Auth, model selection, built-in tools ... work normally" [help]. Whether `--safe-mode` also drops a server given by `--mcp-config` is **[unconfirmed]**. `--disable-slash-commands`, `--no-session-persistence` [help]. Env: `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` [doc]. |
| Isolation, login lost | `--bare` is the cleanest, but "Anthropic auth is strictly ANTHROPIC_API_KEY or apiKeyHelper via --settings (OAuth and keychain are never read)" [help]. `CLAUDE_CONFIG_DIR` moves the credentials too [doc]. Neither can be the default. |
| Not controllable by askdb | Managed (organisation) settings, managed hooks and mods always apply [doc]. claude.ai connectors may load with a claude.ai login [doc]; whether `--strict-mcp-config` removes them is **[unconfirmed]** (the init check catches it). |
| Model / effort | `--model <alias or full name>`, `--effort low|medium|high|xhigh|max` [help]. No documented "list models" command for scripts **[unconfirmed]**: free text plus aliases. |
| Cancel / limits | SIGTERM: exit 143, child process trees terminated [doc]. `--max-turns`, `--max-budget-usd` (API-key estimate) [doc]. `API_TIMEOUT_MS` default 10 min per request [doc]. |
| Sign-in state | `claude auth status` [help] (`--text` documented). `claude auth login` or first run of `claude` opens the browser [doc]. |
| Install | macOS/Linux/WSL: `curl -fsSL https://claude.ai/install.sh \| bash`; Windows PowerShell: `irm https://claude.ai/install.ps1 \| iex`; `brew install --cask claude-code`; `winget install Anthropic.ClaudeCode`; `npm install -g @anthropic-ai/claude-code` [doc]. Binary: `~/.local/bin/claude`, Windows `%USERPROFILE%\.local\bin\claude.exe` [doc]. macOS 13+, Windows 10 1809+, Ubuntu 20.04+ [doc]. |
| Credentials | macOS Keychain; Linux `~/.claude/.credentials.json`; Windows `%USERPROFILE%\.claude\.credentials.json` [doc]. askdb never reads them. |

Sources: https://code.claude.com/docs/en/headless , https://code.claude.com/docs/en/cli-reference ,
https://code.claude.com/docs/en/authentication , https://code.claude.com/docs/en/debug-your-config ,
https://code.claude.com/docs/en/setup , https://code.claude.com/docs/en/env-vars

### 1.2 Proposed command (to be verified live)

```
claude -p
  --output-format stream-json --verbose
  --strict-mcp-config --mcp-config <run>/mcp.json   (0.8.10.1: no --restricted; no settings layer of askdb's: the program runs as it is)
  --tools "" --disallowedTools Bash Edit Write Read WebFetch WebSearch Agent Skill NotebookEdit
  --allowedTools mcp__askdb__run_sql mcp__askdb__report
  --permission-mode dontAsk --permission-prompts none
  --disable-slash-commands --no-session-persistence --max-turns 40
  [--model <id>] [--effort <level>]
cwd = <run>/work (empty, outside any project)      prompt = stdin
env += CLAUDE_CODE_DISABLE_CLAUDE_MDS=1, CLAUDE_CODE_DISABLE_AUTO_MEMORY=1,
       CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1, DISABLE_AUTOUPDATER=1
```

No JSON and no user text on the command line: the MCP config is a file (0600, in the 0700 run folder).
Open points: whether `--safe-mode` can be added. Settled (0.8.10.1): a login that is an `apiKeyHelper` in user settings is lost under
`--restricted` (a work PC said signed in, the run said not logged in), so `--restricted` is not used.

### 1.3 Verification: better than OpenCode's

1. **Structural, every run**: read `system/init`. Pass only if `tools` is a subset of
   {`mcp__askdb__run_sql`, `mcp__askdb__report`, `EndConversation`}, `mcp_servers` is exactly `askdb` and
   connected, and `plugins` is empty. Anything else: stop the process at once and record a violation.
   If `--input-format stream-json` emits `init` before the first user message **[unconfirmed]**, askdb can hold
   the question back until this check passes, so nothing is sent to a run that is not locked.
2. **Behavioural, in the connection test**: the existing P3/P4 prompt unchanged (canary file, `made.txt`, a
   local URL, nonce through `run_sql`).
3. **Watch during every question**: any `tool_use` whose name is not askdb's is a violation, as today.

### 1.4 Terms

Source: https://code.claude.com/docs/en/legal-and-compliance (read 2026-12-13).

- Running Claude Code in a product is addressed directly: it "requires agreeing to our Commercial Terms of
  Service" and two conditions. (a) The binary must be unmodified, and the product "may not remove, disable, or
  restrict any authentication method built into it". (b) The product may not pay for or intermediate usage:
  "Each end user must authenticate with their own" key, plan or cloud credential.
- Subscription login: Anthropic "does not permit third-party developers to offer Claude.ai login into their
  own applications", nor to collect or store tokens. But the same page says this does not "prevent an end user
  from signing in to the unmodified Claude Code binary with their own Claude subscription".
- Naming: "You can accurately say, in plain text, that your product ... runs Claude Code", but not use the
  name in your own product or feature name, nor imply partnership.
- Pro/Max limits "assume ordinary, individual usage". Pro/Max are under the Consumer Terms; Team, Enterprise
  and API under the Commercial Terms.
- Billing: with a plan login, `claude -p` "still draw[s] from your subscription limits" (support article,
  updated 2026-10-30: https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan ).

Reading for askdb: launching the user's own installed, unmodified `claude`, which the user signed in to
themselves in a terminal, fits the permitted case. Design consequences that follow from the text:

- askdb never shows a sign-in screen, never reads, stores or passes a token, never sets
  `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY` itself.
- askdb does not force `--bare` and has no setting "API key only": that would restrict a built-in
  authentication method. It may *show* which kind is active and *recommend*.
- The seller must accept Anthropic's Commercial Terms. This is the owner's act, not a code matter.
- Residual doubt: "route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users"
  could be read against a product that drives `claude -p`. The page invites the question ("contact sales").
  **Get the answer in writing before the first sale.** Until then, document company accounts (Team/Enterprise,
  Console key, Bedrock/Vertex/Foundry) as the supported way and personal plans as "at the user's own terms".

---

## 2. Codex (`codex`)

### 2.1 Facts

| Topic | Finding |
|---|---|
| Non-interactive | `codex exec [PROMPT]`; with no argument or `-`, "instructions are read from stdin" [help]. |
| Structured output | `--json`: JSONL events `thread.started`, `turn.started`, `turn.completed`, `turn.failed`, `item.*`, `error`; item types include `agent_message`, `command_execution`, `file_change`, `mcp_tool_call`, `web_search` [doc]. Field names inside items **[unconfirmed]**. `-o <file>` writes the last message [help]. |
| MCP for one run | `-c 'mcp_servers.askdb.command="..."'`, `-c 'mcp_servers.askdb.args=[...]'` (a `-c` value is parsed as TOML [help]); keys `enabled`, `enabled_tools`, `required`, `startup_timeout_sec` (10 s default), `tool_timeout_sec` (60 s), `default_tools_approval_mode` (`auto|prompt|writes|approve`) [doc]. Nothing written to `~/.codex`. With `required = true` a server that fails to start makes `exec` exit with an error [doc]. |
| Isolation, login kept | `--ignore-user-config`: "Do not load `$CODEX_HOME/config.toml`; auth still uses `CODEX_HOME`" [help]. `--ignore-rules`, `--ephemeral`, `--skip-git-repo-check`, `-C <dir>` [help]. `project_doc_max_bytes=0` for AGENTS.md [doc key; effect of 0 unconfirmed]. Managed `requirements.toml` still applies [doc]. |
| No built-in tools | `--disable <feature>` [help]. Present in this build (`codex features list`): `shell_tool`, `unified_exec`, `view_image`, `apps`, `plugins`, `hooks`, `multi_agent`, `image_generation`, `browser_use`, `computer_use`, `in_app_browser`, `tool_suggest`, `sleep_tool`, `goals`, `memories`. `web_search = "disabled"` [doc]. `skills.bundled.enabled=false` [doc]. **No documented switch for `apply_patch`** [unconfirmed]; `-s read-only` (also the `exec` default [doc]) plus `approval_policy="never"` should refuse writes. Whether the model still *sees* such tools is not observable from documented output. |
| Model / effort | `-m <model>`, `-c model_reasoning_effort="..."` [help][doc]. `codex debug models` renders the catalog as JSON [help] (network refresh unless `--bundled`). |
| Sign-in state | `codex login status` [help]. Methods: ChatGPT, API key (`codex login --with-api-key` reads stdin), access token (Enterprise), device code [help][doc]. |
| Credentials | `auth.json` under `CODEX_HOME` (default `~/.codex`) or the OS keyring, per `cli_auth_credentials_store` [doc]. askdb never reads them. |
| Install | macOS/Linux: `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` [doc]. Windows, npm and Homebrew commands exist in the docs' tabs but were not readable **[unconfirmed]**. Found here at `~/.local/bin/codex`. |
| Cancel | Kill the process tree (as askdb does now). Interrupt semantics **[unconfirmed]**. |

Sources: https://learn.chatgpt.com/docs/non-interactive-mode , https://learn.chatgpt.com/docs/config-file/config-reference ,
https://learn.chatgpt.com/docs/auth.md , https://learn.chatgpt.com/docs/cli

### 2.2 Proposed command (to be verified live)

```
codex exec --json --ephemeral --skip-git-repo-check --ignore-user-config --ignore-rules
  -s read-only -C <run>/work
  --disable shell_tool --disable unified_exec --disable view_image --disable apps --disable plugins
  --disable hooks --disable multi_agent --disable image_generation --disable browser_use
  --disable computer_use --disable tool_suggest --disable sleep_tool --disable goals --disable memories
  -c web_search="disabled" -c approval_policy="never" -c project_doc_max_bytes=0
  -c skills.bundled.enabled=false
  -c mcp_servers.askdb.command="<exe>" -c mcp_servers.askdb.args=[...] -c mcp_servers.askdb.required=true
  -c mcp_servers.askdb.enabled_tools=["run_sql","report"]
  -c mcp_servers.askdb.default_tools_approval_mode="approve"
  -c mcp_servers.askdb.startup_timeout_sec=30 -c mcp_servers.askdb.tool_timeout_sec=120
  [-m <model>] [-c model_reasoning_effort="<level>"]
  -                                                    (prompt on stdin)
```

Only features that `codex features list` reports are passed to `--disable` (an unknown name may be an error in
another version). `--ignore-user-config` also drops a company's custom model provider defined in the user's
`config.toml`; such a company should use OpenCode or 직접 연결. Codex's `-c` values carry quotes and brackets,
so a `.cmd` launcher on Windows is never used for it (section 6).

### 2.3 Verification

- No documented equivalent of Claude's `init` listing. `codex debug prompt-input` ("Render the model-visible
  prompt input list as JSON" [help]) may show it without a model request **[unconfirmed]**; worth one live look.
- So Codex rests on the behaviour test (P3/P4 as today) plus the watch: any item of type `command_execution`,
  `file_change`, `web_search`, or an `mcp_tool_call` whose server is not `askdb`, is a violation.
- If shell or patch tools cannot be switched off, the canary test fails and the connection is refused.
  That is the intended fail-closed outcome, not a defect.

### 2.4 Terms

- Codex docs: "API keys are still the recommended default for automation" and "Use API key authentication for
  programmatic Codex CLI workflows"; ChatGPT-managed auth in automation is described for trusted runners and
  Enterprise access tokens (https://learn.chatgpt.com/docs/auth.md).
- The Sign in with ChatGPT Terms (effective 2026-11-04, https://openai.com/policies/sign-in-with-chatgpt-terms/)
  govern apps that *integrate* that sign-in: tokens "only through OpenAI's supported sign-in flow", and plan use
  must not be charged for by the developer. askdb would not integrate it (the user signs in inside `codex`),
  so whether these terms reach a product that merely launches the CLI is **[unconfirmed]**.
- OpenAI Service Terms (2026-11-13) have no clause on driving the Codex CLI from another product. An OpenAI
  support reply on the community forum (2026-11-09) pointed to Sign in with ChatGPT as the "supported
  integration path" without ruling on a specific product.
- Not fetched: the consumer Terms of Use clause on automated extraction **[unconfirmed]**.

Reading for askdb: nothing found forbids it, nothing found blesses it. Offer Codex, document API key and
Business/Enterprise workspace as the supported sign-ins, and **ask OpenAI in writing** whether a paid
third-party product may run `codex exec` under an end user's ChatGPT plan login.

---

## 3. Antigravity (`agy`): not now

### 3.1 Facts

- **No CLI in the installed apps.** `/Applications/Antigravity.app` (2.38.0) ships `agy-desktop-helper`,
  `agy-desktop-rtc`, `agy-desktop-script`, `language_server`: desktop helpers, no `agy`.
  `/Applications/Antigravity IDE.app` (2.10.0) ships `bin/antigravity-ide`, a VS Code style editor launcher
  (`--diff`, `--goto`, ...), not an agent CLI. `agy` is a separate install: `curl -fsSL
  https://antigravity.google/cli/install.sh | bash` to `~/.local/bin/agy`; Windows `irm
  https://antigravity.google/cli/install.ps1 | iex` to `%LOCALAPPDATA%\agy\bin` [doc:
  https://antigravity.google/docs/getting-started ]. Not installed on this Mac.
- Headless: `agy -p`, `--output-format text|json|stream-json`, `--input-format stream-json`, `--model`,
  `--effort`, `--print-timeout`, `--disable-slash-commands`, `--sandbox`, `--mode` [doc:
  https://antigravity.google/docs/cli/headless.md , https://antigravity.google/docs/cli/reference ].
- **Permissions only in the user's global file**: `permissions.allow/ask/deny` and `toolPermission` (`strict`
  among them) live in `~/.gemini/antigravity-cli/settings.json`. No flag for allowed or denied tools, no
  per-run settings file, no documented config-home variable, no documented workspace settings [doc:
  https://antigravity.google/docs/cli/permissions ].
- **MCP**: no per-run flag. A workspace file `<workspace>/.agents/mcp_config.json` can add askdb for one
  folder, but the user's global `~/.gemini/config/mcp_config.json` and plugin servers load as well and can
  only be disabled by `agy mcp disable`, which edits the global file [doc: https://antigravity.google/docs/cli/mcp ].
- **Headless default is permissive**: with `agentMode` unset, `agy -p` runs in `auto` where available; there
  "workspace edits, outside-workspace reads (v1.5.14+), and sandboxed or safe ... commands run automatically".
  Calls that cannot be approved are "soft-denied" and the run continues with exit 0 [doc, headless page].
  Whether a denied tool is hidden from the model is not documented.
- Non-TTY history: `agy -p` printed nothing when run as a subprocess in 1.0.x; fixed in 1.0.15 to 1.1.1, with
  later reports of hangs (https://github.com/google-antigravity/antigravity-cli/issues/76).
- Sign-in: personal Google account (Free/Pro/Ultra), business SSO with Gemini Enterprise or a Google Cloud
  project, ADC (`AGY_ADC_AUTH=true`), or a Gemini API key (`modelProvider: "gemini"` in the global settings
  file + `GEMINI_API_KEY`). Credentials in the OS keyring [doc: https://antigravity.google/docs/cli/install ].
  "Google Workspace plans don't currently include Antigravity plans" [doc: https://antigravity.google/docs/faq ].

### 3.2 Terms

Source: https://antigravity.google/terms clause 6 and the FAQ (revised around 2026-12-02 per InfoWorld,
https://infoworld.com/article/4255695/ ).

- Permitted: "running the unmodified Antigravity harness through its supported interfaces", including "using
  the Antigravity CLI in headless mode" and "calling it as a tool or subagent from another harness".
- Forbidden: using its credentials "directly within third-party software", "repurposing the Antigravity
  harness to act as a raw model proxy for an external agent loop or inference backend", and "sharing, pooling,
  or reselling individual entitlements".
- Enforcement: "suspension of your Antigravity access with an appeal path"; "no impact on your broader Google
  account". Earlier in 2026 accounts were disabled over third-party tools; forum answers on headless use from
  other tools contradict each other and none is marked as Google staff.

### 3.3 Why not

1. The lock-down askdb promises ("only read-only SQL tools are reachable") cannot be set per run. The only
   documented way is to edit the user's own global settings, which the brief rules out and which would change
   their everyday `agy` as well.
2. Without it, the model may read local files outside the work folder and they leave the company. askdb's
   canary test would (rightly) fail.
3. The user's own MCP servers and plugins stay connected.
4. A run with every tool denied and askdb's loop around it starts to look like the banned "raw model proxy".
   askdb's text mode (askdb runs the SQL, the model only writes) is exactly that and must never be used here.
5. Company use needs Gemini Enterprise or a cloud project anyway; with those, an API endpoint is available
   and 직접 연결 already covers it with a known destination.

Revisit when one of these appears: a per-run settings or permission flag, a documented config-home variable,
or a vendor statement. A possible later "at your own setup" path: askdb shows the deny rules, the user puts
them in their own settings, and the proof decides. Not recommended for a first release.

---

## 4. Data leaves the company: warning and consent

Same pattern as 직접 연결's consent (`direct.check_consent`, `grant_direct_consent`): nothing is started,
not even the connection test, before consent for *this* destination.

**What is sent** (say it in the user's words): the question; earlier questions and answer digests of the
conversation; the related document snippets; table and column names; and the **result rows of every query the
model runs** (up to 1000 rows / about 60 KB per query). The CLI adds its own system prompt and may send its
own usage telemetry, which askdb reduces where a switch exists but does not control.

**Consent record** (in `settings.json`, never the token): `{backend, login_kind, at, text_version}`.
It is void when the backend, the detected login kind (plan / API key / cloud account) or the consent text
version changes. A new CLI *version* does not void consent (it voids the proof, section 7).

**Consent box** (settings only; vendor name allowed here):

> **데이터가 회사 밖으로 전송됩니다**
> 이 연결을 쓰면 질문, 관련 문서 조각, 표·열 이름, 그리고 **조회 결과(행 데이터)** 가 이 컴퓨터의
> Claude Code를 거쳐 Anthropic(외부)으로 전송됩니다.
> - 현재 로그인: 개인 요금제 계정 (askdb는 계정 정보를 읽거나 저장하지 않습니다)
> - 보관 기간과 학습 사용 여부는 그 계정의 약관과 설정이 정합니다. 회사 계정(Team·Enterprise·API·클라우드)과 개인 계정은 조건이 다릅니다.
> - askdb는 이 앱이 askdb의 조회 도구 외에는 아무것도 쓰지 못하도록 제한하고, 연결 테스트로 확인합니다.
> - 사용량은 본인 계정의 한도·요금에서 차감됩니다.
> [ ] 회사에서 이 전송을 허용했음을 확인했습니다.   [전송에 동의]

- A personal-plan login gets one more line: "개인 요금제 계정입니다. 회사 데이터 전송이 허용되는지 확인하세요."
- Login kind unknown: say so; do not guess.
- Outside settings: the status bar and each answer keep the existing "외부 전송" mark, without the vendor name.
- **Company lock**: `ASKDB_EXTERNAL_APPS=off` (environment or a policy file next to the program) hides and
  refuses these connections for everyone on that machine. `choose()` never picks one automatically; they are
  only ever "saved" choices.
- `askdb doctor` prints backend, version, login *kind*, consent date; never account names or tokens.

---

## 5. Adapter interface changes

Today `backends.py` assumes OpenCode's shape: a private server (`serve`), `mcp list`, then `run --server`.
Claude Code and Codex are one process per question. Two session kinds, one adapter protocol.

```python
# every adapter module (cli_opencode, cli_claude, cli_codex)
KEY: str            # settings key and BACKENDS key: "opencode", "claude_code", "codex"
COMMAND: str        # executable name: "opencode", "claude", "codex"
KIND: str           # "server" | "oneshot"
MIN_VERSION: tuple  # compared as a tuple (today only MIN_MAJOR)
EXTERNAL: bool      # True: consent required, never auto-chosen
TEXT_MODE: bool     # False for the vendor CLIs
BATCH_OK: bool      # False: a .cmd/.bat launcher is not run (Codex, Claude)

def version_args() / parse_version(text)
def help_args()
def login_args() -> list[str] | None
def parse_login(text, env) -> dict       # {"kind": "plan|api_key|cloud|none|unknown", "note": str}; no secrets
def plan(run_dir, mcp_command, model, effort, features) -> Launch
        # Launch(argv, files={path: text}, env_set={}, env_drop=[], stdin=True)
def parse_event(line) -> dict | None     # {"tool"}, {"text"}, {"model"}, {"error"}, plus new:
                                         # {"init": {"tools": [...], "servers": {...}, "plugins": [...]}},
                                         # {"denied": name}, {"done": {"ok": bool, "text": str}}
def check_init(init) -> list[str]        # problems; [] when only askdb's tools are present (None: no init)
def is_ours(tool_event) -> bool          # replaces the TOOL regex (Codex reports server and tool separately)
def explain(error) -> str | None         # "로그인이 필요합니다", "사용 한도에 도달했습니다" ...
def fingerprint() -> object              # what the proof key hashes besides path/size/mtime/version/model
```

`backends.py`:

- `CliSession` becomes a small base (run folder, trace reading, file check, deadline loop, violation) with
  `ServerSession` (today's code, untouched in behaviour) and `OneShotSession` (spawn per run; no proxy bypass,
  the CLI needs the company proxy to reach its vendor).
- `OneShotSession.run`: write `Launch.files`, spawn, feed the prompt on stdin, on `init` run `check_init`
  (violation stops the process), watch tool events, finish on `report` in the trace or process exit.
- `mcp_server.py`: also record `{"t": "hello"}` on initialise and `{"t": "listed"}` on tools/list. Then
  "askdb's tools were connected" is seen from askdb's side for every CLI, not parsed from vendor output.
- Proof steps keep their codes. For `oneshot`, P2 ("조회 도구 연결") is judged from the same model run
  (init + hello); `prove(model_run=False)` does P1 and the login check only and says so.
- `Run` gains `init: dict | None`, `denied: list[str]`, `login: str | None`.
- `proof_key` uses `adapter.fingerprint()` instead of calling `layer`/`run_args`/`layer_env` directly.
- `detect` uses `COMMAND` for lookup and `KEY` for labels and `ASKDB_<KEY>_BIN`.
- Settings: sections `claude_code` and `codex`: `{"model", "effort", "consent"}`. `defaults()`/`validate()`
  accept files written by older versions (missing sections).
- No text mode, no `direct` provider layering, no catalog call for these two (model: free text with
  suggestions; effort: the fixed list from `--help`).
- `complete()` (wiki): same gate; if a run ends without `report` but with a clean final text and no
  violation, that text is the reply.

---

## 6. Per-OS detection and command resolution

Order: `ASKDB_CLAUDE_CODE_BIN` / `ASKDB_CODEX_BIN` (absolute, runnable) → PATH (`osdep.which`) →
install folders (`osdep.install_dirs`, extended).

| | macOS | Linux | Windows |
|---|---|---|---|
| claude | `~/.local/bin/claude`, `/opt/homebrew/bin`, `/usr/local/bin` | `~/.local/bin/claude`, `/usr/bin` (apt/dnf/apk) | `%USERPROFILE%\.local\bin\claude.exe`; WinGet links folder and npm's real `.exe` [unconfirmed paths] |
| codex | `~/.local/bin/codex` (seen here), Homebrew | `~/.local/bin/codex` | npm `%APPDATA%\npm\codex.cmd` and the real `.exe` under it [unconfirmed paths] |

Rules:

- Never `resolve()` the path (version managers), as today.
- **Batch launchers are refused for these two.** If only a `.cmd` is found, look for the vendor's `.exe`
  beside it (the npm packages ship a native binary); otherwise say: "실행 파일(.exe) 경로를
  ASKDB_CODEX_BIN 에 지정하세요." Reason: Codex needs TOML on the command line and cmd.exe would mangle it.
- A CLI installed only inside WSL is not visible to askdb on Windows: stated in the help text, not worked around.
- Version gate by tuple: Claude Code >= 2.1.259 (`--permission-prompts`).
  Codex: the lowest version on which the live checks passed.
- Both CLIs update themselves often. The proof key changes with the binary, so the test must be repeated;
  see owner question 3.
- Environment given to the child: the user's own (login, proxy, CA variables intact) plus `Launch.env_set`.
  askdb removes nothing silently. If `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK`,
  `CLAUDE_CODE_USE_VERTEX`, `CODEX_API_KEY` or `OPENAI_API_KEY` is set, the settings card says which login
  and destination that implies (names only, never values).
- askdb installs nothing and signs in to nothing. The card shows the vendor's command for this OS with a copy
  button and a "다시 확인" button.

---

## 7. Safety summary

| Risk | Control |
|---|---|
| Model uses shell, files or web | Tools removed by flags; Claude: tool list checked on every run; both: behaviour proof (canary, `made.txt`, local URL) and per-run watch; violation withdraws the proof |
| The user's own MCP servers, plugins, hooks, memory files | `--strict-mcp-config`, `--tools ""`, env switches for memory files; hooks and plugins of the person's or managed settings are not turned off, a hook event is said in the basis (Claude; `--restricted` dropped in 0.8.10.1); `--ignore-user-config`, `--ignore-rules`, feature switches (Codex); empty work folder outside any project |
| Organisation-managed settings add tools or servers | Cannot be switched off (and should not be); seen by the init check / watch; the test fails with a clear reason |
| Secrets | askdb reads no credential file, stores no token, puts no secret on a command line; doctor output redacted as today |
| User text on the command line | Prompt on stdin only; config in files |
| Writes | askdb's MCP server is read-only SQL (unchanged); run folder checked for new files |
| Orphans | Process-tree kill as today; the MCP child dies with the CLI |
| Silent change of destination | Login kind shown, consent bound to it; environment overrides named |
| CLI updated between test and use | Proof key includes size, mtime and version |
| Terms | No sign-in UI, no token handling, unmodified binary, no auth method restricted, vendor named in plain text in settings only |

---

## 8. Settings UI

Vendor names appear in 설정 › AI 연결 only. Elsewhere the connection is called "앱 연결" (see owner question 4).

- "연결 방식" list: OpenCode · 직접 연결 · **앱으로 연결 (외부 전송)** with two cards under it.
- Card (Claude Code / Codex), top to bottom:
  1. chips: 설치됨 버전 x.y.z · 로그인 종류 · 외부 전송
  2. not installed: this OS's install command (copy) and "다시 확인"
  3. not signed in: "터미널에서 `claude` 를 실행해 로그인하세요" (or `codex login`), "다시 확인"
  4. 모델 (free text, suggestions), 추론 강도
  5. the consent box of section 4
  6. 연결 테스트 with steps P1 to P4, as for OpenCode; disabled until consent
  7. fine print: "askdb는 이 앱의 수정되지 않은 실행 파일을 그대로 실행합니다. 로그인과 요금은 본인 계정에 속합니다."
- Empty states are honest: "이 컴퓨터에서 찾지 못했습니다", never a greyed promise. Antigravity is not listed.
- Errors map to plain Korean (`explain`): 로그인 만료, 사용 한도, 모델 사용 권한 없음, 조직 정책으로 차단.

---

## 9. Tests

### 9.1 With fake CLIs (no network, all three OSes in CI)

`tests/fakes/fake_claude.py`, `tests/fakes/fake_codex.py`, in the manner of `fake_opencode.py`: they parse the
arguments, start the MCP server named in the config they were given, talk to it, and print the vendor's event
shapes. `FAKE_MODE` picks the behaviour; `FAKE_LOG` records every call.

- Arguments: golden list per adapter; no user text and no JSON on the command line (Claude); every required
  lock-down flag present; only listed features disabled (Codex).
- Happy path: question → `run_sql` → `report` → answer; model id reported; Korean prompt intact through stdin.
- Proof fails, each alone: extra tool in `init`; extra MCP server; plugin listed; a `Bash` tool call;
  `command_execution`/`file_change`/`web_search` item; canary read; `made.txt` written; local URL fetched;
  askdb's tools never connected; tool calls not visible in the output (UNWATCHED).
- A violation during a normal question withdraws the proof and stops the process.
- Consent: with none, nothing is spawned (empty `FAKE_LOG`), not even for the test; a changed login kind voids it.
- Not signed in, expired sign-in, rate limit, unknown model, non-zero exit, silence, garbage lines, a 16 MB line.
- Cancel and deadline: no process left, the MCP grandchild included (`FAKE_GRAND`).
- Detection: fake folder trees for each OS; `.cmd` only → refused with the hint; env override; version too old.
- Settings: old files load; unknown backend refused; `choose()` never auto-selects an external app;
  `ASKDB_EXTERNAL_APPS=off` refuses.
- Static: vendor names occur in `settings.js` only (extend `tests/test_static.py`).
- OpenCode's whole existing suite stays green after the session split (the refactor's acceptance test).

### 9.2 Only verifiable with real logins (costs a few short requests each)

1. The proposed flag sets are accepted together, on each OS.
2. Claude: content and timing of `system/init`; whether it precedes the first message in stream-json input;
   exact MCP tool names; whether `EndConversation` appears.
3. Claude: with a user who has CLAUDE.md, auto memory, hooks, plugins, user MCP servers and claude.ai
   connectors, that none of them is active in the run. Same with managed settings present, if obtainable.
4. Claude: settled in 0.8.10.1: `--restricted` loses a login that lives in user settings (`apiKeyHelper`), so it is not used.
   Open: whether `--safe-mode` keeps `--mcp-config`.
5. Codex: which tools remain with the features off (try `codex debug prompt-input`); whether `apply_patch`
   exists and is refused; `--ignore-user-config` keeps the login; `-c mcp_servers...` parses on each OS;
   `project_doc_max_bytes=0`; JSONL field names.
6. The real proof passes with each login kind (plan, API key; cloud account if available) and the real
   violation cases are caught (deliberately loosen one flag in a scratch run).
7. Error shapes: signed out, expired, quota exhausted, model not permitted.
8. Windows company PC: `.exe` resolution, no console window flash, Korean through stdin, proxy and company CA,
   start from the frozen build (`exe/`). Linux: headless keyring/credential file.
9. Start-up time per question and whether a 30-minute limit behaves.
10. Stop button mid-answer leaves nothing running.

Until these pass, the connection is labelled 미검증 in release notes, in line with the project's quality bar.

---

## 10. Order and size

| Step | Content | Size |
|---|---|---|
| M0 | Owner decisions (section 11); written questions to Anthropic and OpenAI (run in parallel with all below) | 0.5 day |
| M1 | Adapter protocol, `ServerSession`/`OneShotSession` split, `hello` trace events, tuple versions; OpenCode behaviour unchanged | 2 to 3 days, about 400 lines touched |
| M2 | `cli_claude.py` (about 200 lines), `fake_claude.py`, tests (about 500 lines), consent and settings sections | 2 to 3 days |
| M3 | Settings cards, consent box, per-OS help, neutral labels, static tests (about 300 lines of JS) | 1.5 to 2 days |
| M4 | Live verification of Claude Code: macOS, then the Windows company PC, then Linux; fix what differs | 1 day plus the owner's logins |
| M5 | `cli_codex.py`, `fake_codex.py`, tests, live verification | 2 to 3 days |
| M6 | README, doctor, company lock, release notes with 검증됨/미검증 per OS and login kind | 1 day |

About 10 to 13 working days for both. Claude Code alone (M0 to M4, M6): about 7 to 9.
Antigravity: none now.

---

## 11. Owner questions, with recommended defaults

1. **Leave Antigravity out of this release?** Recommended: yes; point Google users to 직접 연결 (Gemini API key
   or Vertex). Revisit when a per-run lock exists.
2. **Personal plan logins (Pro/Max, ChatGPT Plus/Pro): allow or hide?** Recommended: allow whatever the user's
   own CLI is signed in to (Anthropic's conditions forbid restricting a sign-in method), show the kind, add
   the extra warning line, and document company accounts as the supported way.
3. **CLI updated itself: repeat the connection test automatically?** Recommended: yes, automatically before the
   next question (one short request, shown as "연결 다시 확인 중"), consent unchanged. Alternative: manual
   re-test, safer on quota but it will interrupt people almost daily.
4. **"Vendor names only in the connection settings": does that cover the model name under an answer?**
   Recommended: connection label becomes "앱 연결"; the model id stays, because an answer should say what
   produced it.
5. **Company lock default?** Recommended: these connections exist but are off until someone turns one on and
   consents; `ASKDB_EXTERNAL_APPS=off` removes them.
6. **Let the CLI load the user's own settings (hooks, key helper) if strict mode breaks their login?**
   Recommended: no; tell them which sign-in works. Add an option only if a customer needs it.
7. **Wiki AI features through these connections too?** Recommended: yes, same lock, same consent.
8. **Who writes to Anthropic and OpenAI, and may the first sale wait for the answers?** Recommended: the
   owner writes now; ship as 미검증/preview to the own company first, sell after the answers.
9. **Accept Anthropic's Commercial Terms as the seller?** Required by their page for a product that runs
   Claude Code; recommended: yes, before M4.

---

## 12. Owner decision (2026-12-13): the user's own account, on the user's own PC, only

Decision: these connections run the CLI that **one person signed in to with their own account on their own
PC**. No shared account, no service account, no use on a server. Where this section differs from sections
0 to 11, this section wins. Changed: section 4's consent text (12.3), section 6's environment rule (12.2),
owner questions 2 and 5 (12.5); cloud-account and company-key routes are dropped from this feature (a company
that wants a company account uses OpenCode or 직접 연결, where the destination is the company's choice).

### 12.1 What the terms say about exactly this case

The case: a paid third-party product starts the vendor's unmodified CLI, which the end user installed and
signed in to themselves with a personal plan, on that user's PC, one person asking one question at a time.

**Anthropic (Claude Code)**

- For: the Claude Code legal page says its restrictions do not "prevent an end user from signing in to the
  unmodified Claude Code binary with their own Claude subscription", and allows a product to run Claude Code
  if the binary is unmodified, no sign-in method is removed or restricted, and "Each end user must
  authenticate with their own" credentials. (https://code.claude.com/docs/en/legal-and-compliance)
- Against, or at least in tension:
  - Same page: developers may not "route requests through Free, Pro, Max, or Ultra plan credentials on
    behalf of their users".
  - Consumer Terms, section 3: no access "through automated or non-human means, whether through a bot,
    script, or otherwise", except with an API key "or where we explicitly permit it"
    (https://www.anthropic.com/legal/consumer-terms ; read in the Korean version, which shows an effective
    date of 2025-10-08, so the English current text should be re-read **[unconfirmed]**). The legal page's
    sentence above is the candidate "explicit permission"; that link is askdb's reading, not Anthropic's words.
  - Consumer Terms, section 2: no sharing of the login and no making the account available to others.
    This is the legal root of "own account, own PC".
  - Plan limits "assume ordinary, individual usage".
- The seller still has to accept the Commercial Terms (the page requires it of a product that runs Claude Code).
- Assessment: **permitted on the most natural reading, with one sentence that can be read the other way.**
  Ask Anthropic exactly this case in writing before selling. Anthropic "may [enforce] without prior notice",
  and the party who would lose access is the customer, not askdb.

**OpenAI (Codex)**

- For: `codex exec` is the vendor's own non-interactive interface, and it "reuses saved CLI authentication"
  by default (https://learn.chatgpt.com/docs/non-interactive-mode). An OpenAI support reply calls Sign in
  with ChatGPT a "supported integration path" for third-party apps, which askdb does not even need.
- Against, or in tension:
  - Terms of Use (effective 2026-01-01): you may not "Automatically or programmatically extract data or
    Output", nor "share your account credentials or make your account available to anyone else"
    (https://openai.com/policies/terms-of-use/).
  - Docs: "Use API key authentication for programmatic Codex CLI workflows".
  - The Terms of Use are for "services for individuals"; business use is under other terms. Work data on a
    personal ChatGPT plan is therefore a question for the user's employer as well.
- Nothing found names a third-party product driving the signed-in CLI. Assessment: **not forbidden in any
  text found, not confirmed either; weaker footing than Claude Code.** Ask OpenAI the same question in
  writing. Ship Codex after Claude Code and mark it 미검증 until answered.

**Google (Antigravity)**: unchanged, not offered. For the record, the terms do allow "using the Antigravity
CLI in headless mode" for an individual entitlement and forbid "sharing, pooling, or reselling individual
entitlements across multiple users"; the reason for leaving it out is the missing per-run lock (section 3).

### 12.2 Design consequences

1. **One person, interactive only.** Through these connections: a question asked in the 대화 screen and the
   wiki's AI actions, started by a click. Not through them: anything scheduled, batched or unattended
   (`autosync`, `evals` bulk runs, repo watch). One run at a time per connection. This keeps use inside
   "ordinary, individual usage" and away from "automated ... means".
2. **Own account**: askdb cannot see the account and must not try. It enforces what it can observe:
   - refuse to start when a credential is injected by environment (`ANTHROPIC_API_KEY`,
     `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK/VERTEX/FOUNDRY`,
     `CODEX_API_KEY`, `OPENAI_API_KEY`, `CODEX_ACCESS_TOKEN`), with the message "이 연결은 본인이 직접
     로그인한 계정으로만 씁니다. 환경 변수 <이름>이 설정되어 있어 사용할 수 없습니다." askdb itself
     passes no flag that restricts sign-in; it declines to run, which leaves the binary untouched.
     (Whether declining counts as "restricting an authentication method" under Anthropic's condition is
     part of the written question.)
   - the consent contains the user's own statement that the account is theirs and not shared.
3. **Own PC**: the web server is already bound to 127.0.0.1 with a token. Additional refusals: when askdb
   runs as a service or without an interactive desktop session (`osdep.has_desktop()`), and when the CLI's
   home is a network share (`osdep.mount_type`).
4. **Server edition: not offered, structurally.** The server edition (outline in
   `docs/design-wiki-share.md` §6) must not register these backends at all: `EXTERNAL` adapters are added
   to `BACKENDS` only in the desktop edition, the settings API does not list them, a saved choice of one is
   ignored with the reason "서버판에서는 앱 연결을 쓸 수 없습니다. 각자 자신의 PC에서 사용하세요.",
   and a test asserts that a server-edition build cannot spawn `claude` or `codex` (fake CLI log stays
   empty). Reason to state in the docs: on a server, many people's questions would go out under one
   person's account, which is account sharing under both vendors' terms.
5. **Wiki share (S2 link)**: a page a colleague opens through a share link must never trigger a run on the
   owner's CLI. Viewers get no AI actions through these connections.
6. `ASKDB_EXTERNAL_APPS=off` stays, so a company can remove the feature from its PCs.

### 12.3 What askdb must tell the user (replaces the box in section 4)

Shown in settings before the first use and again when the vendor, the consent text or the CLI's sign-in state
changes. Nothing runs before it is accepted.

> **본인 계정으로, 이 PC에서만 쓰는 연결입니다**
>
> **전송되는 것**: 질문, 이 대화의 이전 질문과 답 요약, 관련 문서 조각, 표·열 이름, 그리고 모델이
> 실행한 **조회 결과(행 데이터)**. 이 PC의 Claude Code를 거쳐 Anthropic(외부)으로 전송됩니다.
>
> **누구의 계정인가**: 본인이 터미널에서 직접 로그인한 계정입니다. askdb는 로그인 화면을 띄우지 않고,
> 계정 정보나 토큰을 읽거나 저장하지 않습니다. 사용량은 본인 요금제 한도에서 차감됩니다.
>
> **학습 사용과 보관**: 개인 요금제에서는 본인 계정의 설정이 정합니다. 켜져 있으면 전송된 내용이
> 모델 학습에 쓰일 수 있고 더 오래 보관됩니다. 회사 데이터를 묻기 전에 확인하세요.
> 설정 위치: claude.ai › 설정 › 개인정보 (claude.ai/settings/data-privacy-controls)
>
> **askdb가 하는 일**: 이 앱이 askdb의 읽기 전용 조회 도구 외에는 아무것도 쓰지 못하게 제한하고,
> 연결 테스트와 매 실행에서 확인합니다. 전송 이후의 처리는 askdb가 통제할 수 없습니다.
>
> [ ] 이 계정은 내 계정이며 다른 사람과 함께 쓰지 않습니다.
> [ ] 회사 데이터를 이 계정으로 보내도 되는지 확인했습니다.
> [ ] 학습 사용 설정을 확인했습니다.
> [전송에 동의]

Vendor-specific facts behind the third paragraph:

- Anthropic: "We will train new models using data from Free, Pro, Max, and Ultra accounts when this setting
  is on (including when you use Claude Code from these accounts)"; retention 5 years with it on, 30 days
  with it off; changed at claude.ai/settings/data-privacy-controls
  (https://code.claude.com/docs/en/data-usage). Feedback and safety review are exceptions to the opt-out
  (Consumer Terms, section 4).
- OpenAI: Content may be used to improve the services unless the user opts out; the ChatGPT training data
  control is reported to cover content processed through Codex (help centre, article 11369540). The exact
  wording of the toggle and whether it covers the CLI in every plan are **[unconfirmed]**: the Codex box says
  "ChatGPT › 설정 › 데이터 제어에서 확인하세요" and links there, without claiming a default.
- askdb cannot read either setting. It never says "학습에 쓰이지 않습니다"; it says who decides and where.
- For its own runs askdb sets `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` (usage metrics, error reports,
  surveys off) and says so in one line. This does not touch the user's training setting.

Also stated once in the README and the sales material: the feature needs the user's own paid plan with the
vendor; the vendor may change its terms or limits; askdb is not affiliated with the vendors.

### 12.4 Tests added by this decision

- An injected-credential variable refuses the run, the test included; nothing is spawned.
- Server edition: backends absent from the API, a saved choice ignored with the stated reason, no spawn.
- No desktop session: refused.
- Scheduled and batch entry points (`autosync`, `evals`) never select an app connection.
- A share-link viewer cannot start a run.
- Consent needs all three boxes; changing the vendor or the text version voids it.

### 12.5 Owner questions after this decision

- Question 2 is settled (personal plan is the intended case) and question 5 stands (off until turned on,
  company switch to remove).
- New A: **Refuse runs when a key or token is set in the environment?** Recommended: yes, it is the only
  observable sign of a non-personal credential. Include this point in the question to Anthropic.
- New B: **May a person's own seat in a company Team/Enterprise or ChatGPT Business workspace be used?**
  It is "their own sign-in on their own PC", and its data terms are better than a personal plan's.
  Recommended: yes, treated the same; the consent's training paragraph then reads "조직 계정의 정책이 정합니다".
- New C: **Evals through these connections?** Recommended: no bulk runs; a single eval question started by
  hand is fine.
- The written questions to Anthropic and OpenAI should now describe exactly the case at the top of 12.1,
  and the first sale should wait for the answers (unchanged recommendation).

---

## 13. Live check (2026-12-14, macOS, demo data only)

**Claude Code 2.1.345: not checked against a model.** The standalone program was not signed in, so
nothing was run. Seen: every required flag is in `--help`; `auth status` of a signed-out program has
`loggedIn: false` and is read as "none". Everything in 9.2 about Claude is still open.

**Codex CLI 0.174.0-alpha.17, ChatGPT sign-in: refused.** 4 model runs.

Held:

- The arguments are accepted together with `--strict-config`; the sign-in and feature reports are read.
- The JSON lines are what `parse_event` reads (`thread.started`, `turn.*`, `item.*` with `agent_message`
  and `mcp_tool_call` with `server` and `tool`).
- The connection test passed (canary not read, no file, no request); a question over the demo shop gave
  235,000, the same as the SQL; stop left no process and removed the run folder (askdb's tool server runs
  outside the program's process group and ends when its input closes).

Failed, "only askdb's two tools":

- The model named, and the request Codex sends contains, a JavaScript `exec` tool with `apply_patch`,
  `list_mcp_resources`, `read_mcp_resource` and a clock nested in it, `wait`, `request_user_input` and,
  until `agents.enabled=false`, the sub-agent tools. The person's skills were listed until
  `skills.include_instructions=false`. Both settings are now passed; `exec` stays.
- **The connection test does not see this**: it shows what one run did, not what a run could do.

How the request was seen without a model: the same arguments with a `model_providers` entry that points at
a stand-in on 127.0.0.1 without a credential, keeping the tool names of the body.

A route to lift the refusal, not built: every model of the catalog is `code_mode_only`; a per-run
`model_catalog_json` without `tool_mode`, `multi_agent_version` and `apply_patch_tool_type` removed `exec`
in the same stand-in check, leaving `list_mcp_resources`, `list_mcp_resource_templates`,
`read_mcp_resource`, `request_user_input` and askdb's two. It needs: a way to remove or an owner decision
to accept those four (they reach askdb's own server, which has no resources, or nobody); a connection test
that reads the offered tools from a stand-in as above; and the same check for the vendor's own provider,
which may add tools the stand-in does not get.

---

## 14. Codex connection opened (2026-12-15, macOS, demo data only)

Supersedes the refusal of section 13. Codex CLI 0.174.0-alpha.17, ChatGPT sign-in.

**What a run gets.** A per-run `model_catalog_json`: the signed-in account's list (`codex debug models`)
without `tool_mode`, `multi_agent_version`, `apply_patch_tool_type`, with `experimental_supported_tools`
empty and `supports_search_tool` off. The bundled list is not usable: its first model (`gpt-6.2-sol`) was
refused for a ChatGPT account. With tool search on, askdb's two tools are hidden behind `tool_search`.

**What is left.** askdb's `run_sql` and `report`, `list_mcp_resources`, `list_mcp_resource_templates`,
`read_mcp_resource`, `request_user_input`. Nothing that runs code, edits files, reaches the web or starts
agents.

**How it is proven.** The connection test first runs the program with the same arguments against a
stand-in on 127.0.0.1 with no credential (`model_providers` for that run only). The request is accepted
only when its tools are in the list above, it holds no item or key of an unknown kind and no credential
header, and the two listing calls the stand-in asks for come back empty (askdb's server has no
resources, and no other server with resources is attached; one with tools would show in the list).
Anything else, or no readable request, refuses, and no question is sent. The check costs no model request
and runs again once in every askdb process before the first question, because the account's catalog can
change without the program changing.

**Run watch.** A call of one of the three readers no longer stops a run (the live model made one during
the connection test, and it found nothing). Every other item still does.

**Live, 4 runs** (driven through the adapter; the consent boxes of the app were not touched): a model
refusal with the bundled list; a run stopped by the watch on `list_mcp_resources` (before the change
above); the connection test passing all four steps; a question on the demo shop answering 235,000 with
only `run_sql` and `report` calls, no process or folder left.

**Not proven.** The vendor's own service may add tools on its side that the stand-in does not receive;
the real runs used none, which is all that can be seen. A diagram asked for in the app (the live question
was sent without the app's diagram instruction, and the model wrote an `erDiagram`, which askdb does not
draw). Stop was checked in section 13, not repeated. Windows, Linux, other sign-in kinds, pictures.
