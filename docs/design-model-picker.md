# askdb 0.7: model picker, reasoning effort, stop (director, 2026-12-12)

Base: branch `v07`. A question for which nobody chose a model or a level reaches OpenCode
exactly as before (same `run` arguments, same proof key, same timing key).

## 1. Findings with the real OpenCode 2.3.2

Checked with the real binary, a throwaway `HOME` and a loopback stand-in model
(`@opencode/ai/providers/openai-compatible`). Nothing was installed.

| Question | Finding |
|---|---|
| List models | `opencode models --standalone` prints ids only (`provider/model`), no variants. |
| List variants | `opencode api --standalone GET /api/model` (0.4 s, private server, exits by itself) returns JSON `{"data": [model…]}`; each model has `providerID`, `id`, `name`, `enabled`, `status`, `capabilities.tools` and `variants: [{"id", "settings"}]`. `GET /api/model/default` returns the default model in the same shape. An unknown path prints `HTTP 404 Not Found` with exit code 0. |
| Secrets | Every model and provider object carries `settings` with `baseURL` and **`apiKey`**. askdb parses in memory, keeps only id, name, tools and variant ids, and never logs or stores the raw text. |
| Config | Variants are a list in `opencode.json`: `"variants": [{"id": "high", "settings": {"reasoningEffort": "high"}}]`. `"variants": []` means none. |
| Default variants | A model of an openai-compatible provider **without** a `variants` key is given `low`, `medium`, `high` by OpenCode itself. The company server may ignore `reasoning_effort` or refuse it: the picker says the levels come from the OpenCode settings, and an error from the server is shown as it is. |
| `--model p/m#high` (variant exists) | Accepted; the request to the model carries `"reasoning_effort": "high"` (plus `max_completion_tokens`). |
| `--model p/m#x` (no such variant, or a model with none; case matters) | No request is sent. The JSON output has `{"type":"error","error":{"type":"provider.no-route","message":"Variant unavailable for p/m: x"}}` and the **exit code is 0**. Never a silent no-op, but askdb must read the error event. |
| Default model not configured | `/api/model/default` names a hosted `opencode/…` model, which askdb's layer forbids: treated as "no known default". |

## 2. Decisions

| # | Decision |
|---|---|
| M1 | The catalog comes from `api --standalone GET /api/model` + `GET /api/model/default` (adapter: `catalog_args`, `default_args`, `parse_catalog`, `parse_default`). If that fails, `models --standalone` ids are used and every model's variants are **unknown** (effort picker disabled with a reason). Hosted `opencode/…` and `enabled: false` models are left out. Cached per executable; `?refresh=1` re-reads; a question never waits for it. |
| M2 | Per-conversation choice in the conversation node: `model` (MODEL_ID or absent = project default) and `effort` (variant id `[A-Za-z0-9._-]{1,40}` or absent = 자동, no `#variant`). New conversations have neither. The 설정 default model stays the default. |
| M3 | Server-side checks on `PATCH /chats/{cid}` and again on ask: MODEL_ID, present in the catalog (when the catalog is cached; otherwise MODEL_ID only, never blocking), effort present in that model's variants. |
| M4 | The run gets `--model <model>#<effort>`. Effort on the default model uses the catalog's resolved default id; without one it is refused with a reason. |
| M5 | The connection test (proof) stays per model; the effort does not change the proof key or the text-mode marker (same model, one request parameter). A model without a passing test is listed as "연결 테스트 필요"; asking with it is refused with that reason, and the composer offers "이 모델로 연결 테스트" (`POST /api/settings/test {"model"}`). Text mode follows the chosen model's marker. |
| M6 | Timing key `backend|model-or-default` gains `#effort` only when an effort is chosen; stopped, failed and timed-out answers are never recorded. |
| M7 | Each answer stores `effort` beside `model`; the footer shows `모델 · 추론 높음` (raw variant in the tooltip). Evaluations always use the project default and record the model. |
| M8 | The claude_api backend: no picker (the composer shows nothing; README says the 설정 model is used). |
| M9 | Labels: minimal 최소, low 낮음, medium 보통, high 높음, xhigh 매우 높음, max 최대; any other id shows as itself. Raw id always in the tooltip. |

## 3. Stop

- Stop = cancel the question's task. `CliSession` closes `opencode run` and the private
  `opencode serve` through `osdep.terminate`: SIGTERM to the process group, 5 s, then SIGKILL to the
  group. Measured with the real binary on macOS: `serve` and `run` each lead their own group, but
  serve's MCP child `askdb mcp` gets **its own** process group, so the group signal does not reach
  it; it exits by itself within 3 s once serve is gone (its stdin closes). After a stop mid-run no
  opencode/askdb process remained. Tests start a stand-in that spawns a grandchild and check that
  every pid is gone after a stop, for a running question, a queued one and 모두 중지.
- **Windows note**: children are started with `CREATE_NEW_PROCESS_GROUP`; there is no group
  signal, so `taskkill /T /F /PID` walks the tree of the live parent. A grandchild whose parent
  already exited is not reached; OpenCode keeps its MCP children while it lives, so stopping
  kills the tree before the parent ends. Not verified on a company PC.
- UI: Esc stops the focused tab's question (not while a dialog or menu is open); a stop control
  on a running tab in the tab strip; "모두 중지" when two or more are running
  (`POST /chats/cancel-all`); a stopped answer says "답변을 중지했습니다", keeps the queries that
  already ran, and offers 다시 묻기.
- An OpenCode `error` event (e.g. unknown variant) ends the question with its message instead of
  "답을 제출하지 않고 끝났습니다".

## 4. Unverified (company PC)

The company model's real variants and whether its server accepts `reasoning_effort`; Windows
process-tree cleanup; `api --standalone` behind the company proxy/OPENCODE_CONFIG.
