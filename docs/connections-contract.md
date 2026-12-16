# askdb connections: contract of `askdb/connections.py` (piece 1)
Source design: `docs/design-multi-ai.md` on branch `multi-ai`. Pieces 2 (server), 3 (screens), 4 (compare, judges) build on exactly this.
`connections.py` imports `backends` lazily inside functions (backends imports connections), keeps no file of its own, and never starts a process.

## 1. settings.json version 2 (written by `backends.save_settings`)
```json
{ "version": 2,
  "backend": "opencode",                      // unchanged meaning for readers: the default connection (null: env/auto rule of choose())
  "connections": {"opencode": {"enabled": true, "name": "", "limit": 3},
                  "direct":   {"enabled": false, "name": "", "limit": 3}},   // only connections that were ever listed
  "features": {"wiki_ai": null, "wiki_build": null, "evals": null, "reports": null,
               "judge": {"connections": [], "votes": 1}},
  "legacy_connection": "opencode" | null,
  "claude_api": {"model": null, "consent": {"at": "2026-12-15T14:02:00", "text": 1}} }   // consent key only when granted
```
- Connection id = backend name (`opencode`, `claude_api`, `direct`, each `apps.ADAPTERS` key). An id missing from `connections` means
  `{"enabled": false, "name": "", "limit": default}`. `limit`: opencode/direct/claude_api 1..8 (default 3); apps always 1 (stored as 1, not editable).
- `features[name]` is `null` or `{"connection": id, "model": str|null, "effort": str|null}`; `judge` is `{"connections": [id...], "votes": 1|3}`.
  App ids are refused (ValueError) in `wiki_build` and `evals` (apps are never unattended); on load they become `null`.
- The default connection (what `choose(settings).backend` names) is always enabled; `check` writes `enabled: true` for a saved `backend`.
- Migration (v1 file, or no `connections` key; runs in `validate` and `load_settings`, nothing written until the next save):
  saved `backend` -> enabled, `legacy_connection = backend`; `backend` null -> `legacy_connection = null`, nothing enabled by the file (the default is
  implicitly enabled). Every other connection that is already complete (direct: `direct.problem(section)` is None; app: consent present and a passing
  proof; opencode: a passing proof) is listed `enabled: false`. `claude_api` gets `consent` only when it was the saved `backend`.
  Sections, proofs, vault, text-mode markers, `image_models` are untouched. First save over a v1 file copies it once to `settings.v1.json`.
- Project file `project.yaml`: `ai: {allowed: null | [portable names], default: {connection, model, effort}}`; read by `connections.project_ai(project)`.
  Portable names: `opencode`, `claude_api`, an app id, `direct` or `direct:<host>`. A wrong-typed `allowed` means "nothing allowed" (fails closed).
- Env: `ASKDB_CONNECTION` (like `ASKDB_BACKEND`, used by `choose()` only when no `backend` is saved; app ids ignored), `ASKDB_CONNECTIONS=a,b`
  (narrows the allow-list on this PC), plus the existing `apps.unavailable()` policy.

## 2. Functions (all in `askdb/connections.py`)
```python
STATES = ("ready", "untested", "login", "consent", "blocked", "missing", "off")
CHIPS = {"ready": "사용 가능", "untested": "테스트 필요", "login": "로그인 필요", "consent": "전송 동의 필요",
         "blocked": "이 프로젝트에서 사용 안 함", "missing": "설치 안 됨 · 지원 안 함", "off": "꺼짐"}
SLOW_CHIP = "오래 걸림"

def finish(data: dict, out: dict) -> None                       # backends.validate / load_settings: fills version, connections, features, legacy_connection, claude_api consent
def check_connections(value) -> dict;  def check_features(value) -> dict      # ValueError (Korean) when malformed
def entry(settings, id) -> {"enabled": bool, "name": str, "limit": int}       # defaults applied; no default-enabled logic
def default_id(settings) -> str | None                          # backends.choose(settings).backend
def enabled_ids(settings) -> list[str]                          # default first, then enabled ones, in BACKENDS order
def limit_of(settings, id) -> int
def display_name(settings, id) -> str                           # the person's name, else the label
def project_ai(project) -> {"allowed": list[str] | None, "default": dict | None, "error": str | None}
def portable(settings, id) -> str                               # "direct:<host>" for a direct connection with a host, else id
def allowed(settings, project, id) -> tuple[bool, str | None]   # (ok, why not): ASKDB_CONNECTIONS, project ai.allowed
def find(settings, name) -> str | None                          # exact id or exact display name
def timing_key(choice) -> str                                   # "opencode|default", "opencode|m#high": identical to web.timing_key
def status(settings, id, model=None, project=None, file_error=None, choice=None) -> dict   # choice: use this Choice as is
def resolve(settings, project=None, feature=None, node=None, request=None, file_error=None) -> Resolution
def require(settings, project=None, feature=None, node=None, request=None, file_error=None) -> backends.Choice   # raises ConnectionUnavailable(BackendError) with .refusal
def judge_candidates(settings, project) -> list[str]            # features.judge.connections ∩ allowed ∩ ready ∩ not app
def grant_consent(id) -> None                                   # claude_api only (direct and apps have their own functions)
def merge(settings, backend, changes) -> dict                   # update_settings: new `connections` / `features` (ValueError: default off, bad limit, app in an unattended feature)
def refusal_text(refusal) -> str                                # terminal text; agent.analyst raises SystemExit(text) with .code == 2
def describe(settings, project=None) -> str                                   # `askdb connections` text
# in memory only
health: dict[str, dict]                                         # id -> {"state","reason","at","slow"}
def note_health(id, state, reason=None, slow=False) -> None
def record_time(id, model, seconds) -> None                     # keeps the last 5 per (id, model)
def is_slow(id, model=None) -> bool                             # median of last 5 > 120 s, or last health note slow
def max_asks() -> int                                           # ASKDB_MAX_ASKS, default 3, at most 8
def try_acquire(settings, id) -> bool;  def release(id) -> None  # both caps: this connection's limit and max_asks() over all
def set_waiting(id, n) -> None
def slots() -> {id: {"limit": int, "running": int, "waiting": int}}
```
`Choice` (backends) gains `connection: str | None` (= `backend`, set in `__post_init__`; `compare=False`, so every existing `Choice(...) ==` stays true).

### status() JSON (no secrets)
```json
{"connection": "opencode", "state": "ready", "chip": "사용 가능", "slow": false, "slow_chip": null,
 "ready": true, "reason": null, "label": "OpenCode", "name": "OpenCode", "model": null, "model_label": "기본 모델",
 "destination": "질문, ...", "external": false, "enabled": true, "default": true, "limit": 3, "app": false}
```
`ready` is `state == "ready"`. `reason` is Korean, the text `backends.status_of` gives (never repaired). `external` is true for `claude_api`, apps, and a
direct host that is not loopback or private. `consent` state for `claude_api` is not checked on the default connection (choosing it is the consent, as in v1).
`state` order of checks: off, blocked, missing, consent, login, untested, ready.

### resolve()
`request` / `node` are dicts with optional `connection`, `model`, `effort`. A node with `model` or `effort` but no `connection` names `legacy_connection`
(or the default connection when that is null). Order, the first level that names a connection wins and is then only checked: request, node (chat),
`features[feature]`, project `ai.default`, user default (`backends.choose`, source `saved`/`env`/`auto`). Model/effort come from the same level, else
the connection's own defaults (`settings[id]`); claude_api and apps ignore model/effort of node/request (settings only, as `effective()` does today).
```python
@dataclass
class Resolution:
    ok: bool
    choice: backends.Choice | None   # the Choice to run with; present on refusals too when a connection was named
    level: str                       # "request" | "chat" | "feature" | "project" | "user"
    status: dict | None              # status() of the chosen connection
    refusal: dict | None
```
Refusal object (HTTP 409 body of piece 2, CLI exit code 2). Never another connection is tried; `others` only lists them:
```json
{"error": "connection_unavailable", "connection": "opencode", "state": "untested", "reason": "연결 테스트를 통과해야 ...",
 "level": "chat", "label": "OpenCode",
 "others": [{"connection": "direct", "label": "직접 연결 (llm.corp.example)", "destination": "...", "external": true, "model": "m"}],
 "choices": ["test", "settings", "send_elsewhere"]}
```
`others` = enabled, allowed, `ready` connections other than the refused one (feature rule applies: no app for `wiki_build`/`evals`). `state` may also be
`"unattended"` (an app named for `wiki_build`/`evals`). No connection at all: `connection: null`, `state: "missing"`.

## 3. CLI
`askdb ask|chat PROJECT ... --connection NAME [--model M] [--effort E]` (NAME: id or exact display name); `askdb connections`; `agent.analyst(..., request={connection, model, effort})`.
Exit code 2 on an unknown or unavailable connection; `--model/--effort` are refused for `claude_api` and apps. `askdb settings` adds `켜진 연결: ...` only when more than one is enabled.
`backends.cached_catalog(settings, choice)` / `catalog_state(settings, choice)` take another connection's Choice (default: the current one).
