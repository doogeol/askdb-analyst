# 직접 연결 (주소·API 키) — design

Request: connect the model by typing an address and an API key, besides the existing OpenCode connection.
Format: OpenAI-compatible `<base>/chat/completions` with tools (streamed). Anthropic-compatible: not now (see §1).

## 1. Investigation: can the OpenCode path take a custom provider? — yes

Checked with the real OpenCode 2.3.2 (`scratchpad/ocrun/opencode`), a throwaway `HOME`, loopback fake servers,
`HTTP(S)_PROXY` pointed at a dead port with `NO_PROXY=127.0.0.1,localhost` (any internet fetch would fail):

| Check | Result |
|---|---|
| Provider written only into askdb's layer file (`OPENCODE_CONFIG=<run>/opencode.json`), nothing in the global config | works: `run --model askdb-direct/m` answers |
| Package | `"package": "@opencode/ai/providers/openai-compatible"` is **bundled** in the binary: no `node_modules`, nothing in `~/.cache/opencode` but `bin/`, no install/registry line in the log |
| Key by environment variable | `"apiKey": "{env:ASKDB_DIRECT_KEY}"` → request carries `Authorization: Bearer <value>`; the value is in **no file** under HOME or the run folder afterwards |
| Other header | `"headers": {"X-Api-Key": "{env:ASKDB_DIRECT_KEY}"}` without `apiKey` → only that header is sent |
| Effort | `"variants": [{"id":"high","settings":{"reasoningEffort":"high"}}]` (a list; a map makes the model unavailable) → `--model askdb-direct/m#high` sends `reasoning_effort: "high"`; without `#` none is sent |
| Catalog | `api GET /api/model` lists the model with `capabilities.tools: true` and the **resolved key in `settings`** (askdb never reads the catalog for this connection, §3.4) |
| TLS | self-signed CA: fails with `UNABLE_TO_VERIFY_LEAF_SIGNATURE`; with `NODE_EXTRA_CA_CERTS=<ca.pem>` it answers |
| Bundled `anthropic-compatible` package | present; a later "형식" choice is a one-line package switch. Not built now: no fake for it, so it could not be tested. |

Recommendation: **(a) reuse the OpenCode path.** It brings tool calling, text mode, the restriction proof
(P2–P4) and its per-run watch, the model/effort picker, stop (process-tree kill closes the stream),
concurrent questions and evaluations — all already covered by tests — with one new provider block.
(b), an in-process stdlib client, would be a second agent loop to keep in step. A small stdlib client
is still written, but only for the connection pre-checks and the `/models` listing (§4).

Limits of (a), stated in the docs: OpenCode must be installed (as for the OpenCode connection, but no
model needs to be configured in it); redirects at run time follow OpenCode's fetch (the pre-check refuses
a base URL that redirects, §4); DNS is resolved by OpenCode at run time (the pre-check refuses names that
resolve to link-local). The in-process `claude_api` backend stays as it is.

## 2. Settings and the vault

`settings.json` gains a section (never the key):

```
"direct": {"base_url": null|"https://llm.corp.example/v1", "models": ["id", ...], "model": null|"id",
           "ca_file": null|"/abs/ca.pem", "header": null|"X-Api-Key", "allow_http": false,
           "effort": false, "consent": null|{"host": "llm.corp.example", "at": "<iso>"}}
```
`backend` may be `"direct"`. Loading tolerates a missing/damaged section (defaults), like the others.

`askdb/vault.py` (minimal subset of design-v08 §1.4, same file format so 0.8 can grow it):
`<settings dir>/vault.json` (`settings_path().parent`, so `ASKDB_CONFIG_DIR` applies), dir 0700, file 0600,
written like `settings.json` (temp + `make_private` + `osdep.replace`).
`{"version":1,"items":{"direct":{"kind":"bearer"|"header","origin":"https://host:port","use":"llm",
"value":"…","label":"직접 연결","created_at":"…"}}}`. API: `put(ref, kind, origin, value)`, `get(ref, origin)`
(None when absent; raises if the stored origin differs — a changed address never receives the old key),
`drop(ref)`, `describe(ref) -> {"present", "last4", "origin"}` (`last4` only when the value is ≥ 12 chars),
`scrub(text)`. Values: 1–8000 chars, no CR/LF/NUL/control chars. Every value read or written in this
process is remembered in a module set; `backends.redact` calls `vault.scrub` first, which replaces the
value, its URL-encoded and base64 forms with `<redacted>` — so every existing redacted path (proof
details, `no_answer`, doctor, run errors) also covers the key.

Where the key may never be (each tested): `project.yaml`, `settings.json`, the run folder's layer,
`trace.jsonl`, chats, `_backups/` zips, logs/stderr echo, HTTP API responses, error texts, doctor.

## 3. The `direct` backend

### 3.1 Registry
`BACKENDS["direct"] = cli_opencode` (same adapter); `LABELS["direct"] = "직접 연결"`.
`labels(choice)` for direct returns `("직접 연결 (<host>)", model)`: the status bar and the answer footer
(`entry.backend`) then show the host, never the key or the full URL.
`DESTINATIONS["direct"]` is built per host: `질문, 관련 문서 조각과 조회 결과는 <host> 로 전송됩니다 (직접 연결).`
`choose()`: as now; the default model of direct = `direct.model` or the first of `direct.models`.

### 3.2 Validation (`askdb/direct.py`, `check_settings`)
- `base_url`: ≤ 500 chars, parsed with `urllib.parse`; scheme `https`, or `http` only when the host is
  `localhost`/`127.0.0.1`/`::1` or `allow_http` is true; no userinfo, no query, no fragment; no `{`, `}`,
  whitespace or control chars (OpenCode substitutes `{env:…}`/`{file:…}` in its config text: a base URL
  with `{file:~/.ssh/id_rsa}` would leak a file); host not in 169.254.0.0/16, fe80::/10, 0.0.0.0, `::`,
  and not `metadata`, `metadata.google.internal`; trailing `/` removed. Normalised origin = scheme://host[:port].
- models: each `MODEL_ID`, ≤ 50, no duplicates; `model` ∈ models or null.
- `header`: null or `[A-Za-z0-9-]{1,40}`, not `Authorization` (null means Bearer), `Host`, `Cookie`,
  `Content-*`, `Transfer-*`, `Connection`, `Proxy-*`.
- `ca_file`: null or an absolute path to a readable regular file ≤ 1 MB (no content check beyond that).
- Changing the host clears `consent`. Changing the origin makes the stored key unusable (vault binding):
  the screen then says "주소가 바뀌어 API 키를 다시 입력해야 합니다".

### 3.3 Run
`CliSession` gets an optional `direct: DirectRun` (`provider: dict`, `env: dict`), built by
`direct.run_config(settings)` for `choice.backend == "direct"` only:
- `write_layer` merges `{"providers": {"askdb-direct": {"name": "askdb 직접 연결", "package":
  "@opencode/ai/providers/openai-compatible", "settings": {"baseURL": url, "apiKey"|"headers":
  "{env:ASKDB_DIRECT_KEY}"}, "models": {id: {"name": id, "variants": [...] or []}}}}}` into `adapter.layer(...)`.
  Variants: `[{"id": x, "settings": {"reasoningEffort": x}} for x in ("low","medium","high")]` when
  `effort` is on, else `[]`. No key → neither `apiKey` nor header.
- `server.env` adds `ASKDB_DIRECT_KEY` (when a key is stored) and `NODE_EXTRA_CA_CERTS` (when `ca_file`).
  `osdep.bypass_proxy` stays (loopback only); the user's proxy variables reach OpenCode unchanged.
- `--model askdb-direct/<id>[#effort]`. Model ids in the picker and in `choice.model` are the bare ids;
  `run_model` prefixes the provider for direct.
- The OpenCode backend is untouched: `adapter.layer()` and `proof_key` for `opencode` are byte-for-byte
  as before (a test pins this, so existing proofs stay valid), no provider block, no new variable.
- `askdb mcp` drops `ASKDB_DIRECT_KEY` from its own `os.environ` at start (OpenCode passes its env on to
  local tool servers), so nothing it starts inherits it.
- `proof_key` for direct adds `[origin, path, header, ca_file, effort, sha256(key)[:16] or ""]`: a new
  host, key, CA or header asks for a new connection test.

### 3.4 Status, catalog, picker
`status_of` for direct, in order: OpenCode found and supported → `base_url` set → at least one model →
no stale key (a stored key bound to another origin: "주소가 바뀌어 API 키를 다시 입력해야 합니다"; no key
at all is allowed — some internal servers need none, and the test's 401 tells otherwise) → consent for the current host
(`DIRECT_CONSENT` "직접 연결로 데이터를 보내려면 먼저 전송 동의가 필요합니다.") → proof ok for the key.
`catalog()` for direct is built from settings, no process: models `{"id","name":id,"tools":None,
"variants": ["low","medium","high"] if effort else None}`, `variants_known: true`,
default resolved = `direct.model or models[0]`. `variants None` → `NO_EFFORT`; the picker **hides** the
effort control for direct when the model has none.

## 4. Connection test for direct

Steps: `D1 주소 연결` · `D2 인증` · `D3 모델 확인` · `P1 실행 파일` · `P2 조회 도구 연결` ·
`P3 모델 응답·도구 호출` · `P4 제한 확인`. D1–D3 by `direct.preflight()` (stdlib, in a thread):
- Client: `urllib.request` opener with a redirect handler that **never follows** (3xx → error naming only the
  Location's host), `ProxyHandler(urllib.request.getproxies())` with loopback bypassed, `ssl.create_default_context()`
  + `load_verify_locations(ca_file)` when given, timeout 15 s, `User-Agent: askdb/<version>`. Before
  connecting, the host's resolved addresses are checked against §3.2's blocked ranges.
- D1/D2/D3: `GET <base>/models`. 200 + JSON list → D1, D2 ok; D3 ok when every configured model is listed
  (else fail listing the missing ids). 404/405 on `/models` → D2/D3 by one `POST <base>/chat/completions`
  `{"model": m, "messages":[{"role":"user","content":"ping"}], "max_tokens": 1, "stream": false}`.
- Korean errors (`direct.explain`), never the key or a URL with a path/query; host only:
  401 "API 키가 맞지 않습니다. 키를 다시 입력하거나, 키를 보내는 헤더 이름을 확인하세요." ·
  403 "키는 맞지만 권한이 없습니다. 이 키로 모델을 쓸 수 있는지 관리자에게 확인하세요." ·
  404 "주소나 모델 ID를 찾지 못했습니다. 주소가 …/v1 처럼 API 경로까지 들어 있는지 확인하세요." ·
  429 "요청 한도를 넘었습니다. 잠시 뒤 다시 시험하세요." · timeout "<host>에서 15초 안에 응답이 없습니다.
  회사 프록시·방화벽 설정을 확인하세요." · TLS "<host>의 인증서를 확인하지 못했습니다. 회사 인증서라면
  CA 파일(.pem)을 지정하세요." · DNS/refused · redirect. Upstream body text is shown only after `redact`
  (which scrubs the key) and cut to 300 chars.
- Then P1–P4 exactly as for OpenCode, with the direct layer/env. P3 falls back to text mode as today:
  "도구 호출 안 됨 → 텍스트 방식으로 동작".
- The test refuses to start without consent for the current host (nothing is sent before consent).

## 5. HTTP API (contract for the screen)

- `GET /api/settings`: `backends[]` gains `{"id":"direct","label":"직접 연결","external":true, found/version/
  supported/reason (of OpenCode), "proof", "destination", "direct": {"base_url","host","models","model",
  "ca_file" (tilde),"header","allow_http","effort","consent": {"host","at"}|null,
  "secret": {"present": bool, "last4": str|null, "stale": bool (origin changed)}}}`. `settings.direct`
  mirrors the saved section without the key.
- `PUT /api/settings/direct` `{base_url, models, model, ca_file, header, allow_http, effort}` → 400 with the
  Korean reason; returns the overview.
- `PUT /api/settings/direct/secret` `{"secret": "…"}` (bound to the current origin) · `DELETE` → clears.
  Responses never contain the value.
- `POST /api/settings/direct/consent` `{"host": "…"}` → 409 unless it equals the current host.
- `POST /api/settings/direct/models` → `{"models": [ids]}` read from `<base>/models` with the stored key
  (not saved); errors as in §4.
- `PUT /api/settings {"backend":"direct"}` works as for the others. All writes: no question/test running
  (`no_ask_and_no_test`).

## 6. Screen (설정 → AI 연결)

A third choice "직접 연결 (주소·API 키)", chip "외부 전송". Detail: 주소 (placeholder
`https://llm.example.com/v1`), API 키 (`type=password`, `autocomplete=off`; when present "저장됨 ••••1234"
with 바꾸기 / 지우기; the field is emptied after saving and never filled from the server), 키를 보낼 헤더
(기본: Authorization: Bearer), 모델 ID (typed, one per line, or 목록 불러오기), 기본 모델, CA 파일 경로,
"내부망 http 허용" (with warning "http는 키와 질문이 암호화되지 않고 전송됩니다"), "추론 강도 단계 보내기".
Choosing direct (or saving a new host) opens the consent dialog: "질문, 관련 문서 조각, 조회 결과가
<host> 로 전송됩니다. 이 주소를 운영하는 곳이 데이터를 보관·이용할 수 있습니다. 회사 규정상 보내도 되는 곳인지
확인하세요." [동의하고 사용] [취소]. Status bar and footer show `직접 연결 (<host>)`. Strict CSP, `h()`/
`textContent` only, no vendor/model brand names in labels or examples.

## 7. Tests (new `tests/test_direct.py`, plus additions)
validation table (schemes, userinfo, query, braces, 169.254, metadata, IPv6, header names); vault 0600 /
origin binding / scrub forms / describe has no value; layer for opencode unchanged (pinned) and direct layer
shape; env carries the key and the layer file does not; proof key changes with host/key/CA; preflight
against a loopback fake for 200/401/403/404/429/timeout/redirect-to-other-host/TLS (self-signed via
`ssl` with a generated cert only if `openssl` is absent → skip); upstream body echoing the key is redacted;
API never returns the key (scan every response of a full flow); backup zip has no key bytes; consent
cleared on host change and enforced by status/test; a question end-to-end through the fake OpenCode with
the direct backend (tool mode and text mode), stop, two concurrent questions, an evaluation.
