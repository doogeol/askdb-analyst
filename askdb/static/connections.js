// Several AI connections at once: the cards of 설정 › AI 연결, the number of 설정 › 대화, and what the composer, the
// running line and the answer need to say about a connection. The server's shape is GET /api/connections
// (docs of the multi-llm contract); the page never decides whether a connection works, it shows what the server says:
// a word (사용 가능 / 확인 필요 / 오류 / 꺼짐), the reason and the fix as text. A connection test is optional.
import { h, icon, fill, btn, busy, callout, confirmDialog, openDialog, openMenu, switchControl, toast, num } from "./ui.js";

const TONE = { ok: "good", check: "warn", error: "crit", off: "" };
const FOLLOW = "따라감";
const LIMITS = Array.from({ length: 20 }, (_, i) => i + 1);
const PURPOSES = ["chat", "wiki", "image", "summary", "judge"];
const AUTO_SAYS = "켜 두면 한 연결이 시작하지 못하거나 요청 한도에 걸렸을 때, 이미 켜 두고 전송에 동의한 다른 연결로 자동으로 넘깁니다. "
  + "꺼져 있으면 질문은 고른 연결로만 가고, 안 되면 이유를 보여 줍니다.";
const ORDER_SAYS = "자동 전환할 때 앞에서부터 차례로 봅니다. 켜져 있지 않은 연결은 건너뜁니다.";

let app = null;
let data = null;       // the last GET /api/connections
let loadError = null;
let loading = null;
const painters = new Set();
const watchers = new Set();
const catalogs = new Map();  // id -> { cat, error, loading }

export const cards = () => data?.connections ?? [];
export const enabled = () => cards().filter((c) => c.enabled);
export const defaultCard = () => cards().find((c) => c.default) ?? null;
export const byId = (id) => cards().find((c) => c.connection === id) ?? null;
// More than one connection is turned on: only then do the composer and the running line name connections.
export const multi = () => enabled().length > 1;
export const state = () => data;
export const watch = (fn) => { watchers.add(fn); };

export const levelTone = (card) => TONE[card.level] ?? "";
export function levelChip(card) {
  return h("span", { class: `chip ${levelTone(card)}`.trim(), "data-level": card.level },
    card.level === "ok" && icon("tick"), (card.level === "check" || card.level === "error") && icon("warn"), card.level_chip);
}

function take(next) {
  data = next;
  loadError = null;
  for (const fn of [...painters, ...watchers]) fn();
}

// Reads the list; the cards of the settings page, the picker and the running line all draw from it.
export function load(given = app) {
  app = given;
  if (loading) return loading;
  loading = app.api("/api/connections").then(take, (error) => {
    loadError = error;
    for (const fn of painters) fn();
  }).finally(() => { loading = null; });
  return loading;
}

const send = async (path, method, body) => {
  const reply = await app.api(path, method, body);
  if (reply.connections) take(reply);
  else if (reply.connection) take({ ...data, connections: cards().map((c) => (c.connection === reply.connection.connection ? reply.connection : c)) });
  return reply;
};
const patch = (id, body) => send(`/api/connections/${id}`, "PATCH", body);
export const setLimit = (id, limit) => patch(id, { limit });
const put = (body) => send("/api/connections", "PUT", body);

// --- the models of one connection ---------------------------------------------------------------------

export const catalogOf = (id) => catalogs.get(id) ?? null;
export function loadCatalog(id, refresh = false, given = app) {
  app = given;
  const known = catalogs.get(id);
  if (known?.loading) return known.loading;
  if (known?.cat && !refresh) return Promise.resolve(known.cat);
  const entry = { cat: known?.cat ?? null, error: null, loading: null };
  entry.loading = app.api(`/api/connections/${id}/models${refresh ? "?refresh=1" : ""}`).then((cat) => {
    entry.cat = cat;
    return cat;
  }, (error) => { entry.error = error; return null; }).finally(() => {
    entry.loading = null;
    for (const fn of painters) fn();
    for (const fn of watchers) fn();
  });
  catalogs.set(id, entry);
  return entry.loading;
}

// --- 설정 › AI 연결 ------------------------------------------------------------------------------------

const checks = new Map();  // id -> { error, ok } of the last asked check, while it is shown
const polling = new Map();
const opened = new Set();  // cards whose model list is open

// Asked from the card: starts the check and watches it. Never required before asking.
async function check(id) {
  try {
    await app.api(`/api/connections/${id}/check`, "POST", {});
  } catch (error) {
    checks.set(id, { ok: false, error: error.message });
    toast(error.message);
    return;
  }
  checks.set(id, { running: true });
  await load();
  watchCheck(id);
}

function watchCheck(id) {
  if (polling.has(id)) return;
  const step = async () => {
    let reply;
    try {
      reply = await app.api(`/api/connections/${id}/check`);
    } catch (error) {
      polling.delete(id);
      checks.set(id, { ok: false, error: error.message });
      await load();
      return;
    }
    if (reply.running) {
      polling.set(id, setTimeout(step, 1000));
      for (const fn of painters) fn();
      return;
    }
    polling.delete(id);
    checks.set(id, { ok: !!reply.ok && !reply.error, error: reply.error || null });
    await load();
    toast(reply.ok && !reply.error ? `${byId(id)?.name ?? "연결"}을(를) 확인했습니다` : `${byId(id)?.name ?? "연결"} 확인 결과: ${reply.error || "통과하지 못했습니다"}`);
  };
  polling.set(id, setTimeout(step, 600));
}

const usageLine = (card) => {
  const u = card.usage || {};
  const live = card.running || card.waiting ? ` · 지금 ${num(card.running || 0)}개 실행${card.waiting ? `, ${num(card.waiting)}개 대기` : ""}` : "";
  if (!u.runs) return `아직 쓰지 않았습니다${live}`;
  const tokens = u.tokens_in || u.tokens_out ? ` · 토큰 입력 ${num(u.tokens_in || 0)} · 출력 ${num(u.tokens_out || 0)}` : "";
  return `사용 ${num(u.runs)}회 (성공 ${num(u.ok || 0)}, 실패 ${num(u.failed || 0)})${tokens}${live}`;
};

function modelList(card) {
  const found = catalogs.get(card.connection);
  if (!found || found.loading) return h("p", { class: "help" }, "모델 목록을 불러오는 중입니다.");
  if (found.error) return h("p", { class: "help" }, `모델 목록을 가져오지 못했습니다: ${found.error.message}`);
  const cat = found.cat;
  if (!cat) return null;
  if (cat.supported === false || cat.app) return h("p", { class: "help" }, cat.reason || "이 연결은 앱 자체의 설정에 따라 모델을 정합니다. 여기서 고르지 않습니다.");
  const models = cat.models || [];
  if (!models.length) return h("p", { class: "help" }, cat.error || "모델이 없습니다.");
  return h("ul", { class: "cx-models" }, models.map((m) => h("li", null,
    h("span", { class: "cx-model-id" }, m.id), m.name && m.name !== m.id && h("span", { class: "help" }, m.name),
    m.proven && h("span", { class: "chip good" }, "확인됨"), m.failed && h("span", { class: "chip crit" }, "확인 실패"))));
}

function modelCount(card) {
  const cat = catalogs.get(card.connection)?.cat;
  if (!cat) return "모델 목록";
  if (cat.supported === false || cat.app) return "모델 목록 · 앱 설정에 따름";
  return `모델 목록 · ${num((cat.models || []).length)}개`;
}

function cardView(card, hooks, rerender) {
  const id = card.connection;
  const why = (card.level === "check" || card.level === "error") && (card.reason || card.fix);
  const asked = checks.get(id);
  const running = card.checking || asked?.running;
  const limits = h("select", { id: `cx-limit-${id}`, "data-key": `cx-limit-${id}`, "aria-label": `${card.name} 동시에 실행할 수`,
    onchange: async (e) => {
      const value = e.currentTarget.value;
      try {
        await setLimit(id, value === "" ? null : Number(value));
      } catch (error) {
        toast(error.message);
        rerender();
      }
    } },
  h("option", { value: "", selected: card.limit == null }, `${FOLLOW} (전체 ${num(data.max_runs)})`),
  LIMITS.map((n) => h("option", { value: String(n), selected: card.limit === n }, `${n}개`)));
  const details = h("details", { class: "cx-models-box", open: opened.has(id) || null,
    ontoggle: (e) => {
      if (e.currentTarget.open) {
        opened.add(id);
        if (!catalogs.get(id)?.cat) loadCatalog(id);
      } else opened.delete(id);
    } },
  h("summary", { "data-key": `cx-models-${id}` }, icon("chev-down", "chev"), modelCount(card)),
  opened.has(id) && modelList(card));
  return h("article", { class: `cx-card${card.default ? " is-default" : ""}${card.enabled ? "" : " is-off"}`, "data-key": `cx-${id}`, "data-level": card.level,
    "aria-labelledby": `cx-name-${id}` },
  h("header", { class: "cx-head" },
    h("h3", { id: `cx-name-${id}` }, card.name || card.label),
    card.default && h("span", { class: "chip accent" }, "기본"),
    levelChip(card),
    card.external && h("span", { class: "chip warn" }, "외부 전송")),
  why && h("p", { class: `cx-why ${card.level}` }, h("b", null, card.reason), card.fix && ` ${card.fix}`),
  asked && !asked.running && !running && (asked.error ? h("p", { class: "cx-why error" }, `확인 결과: ${asked.error}`)
    : asked.ok && h("p", { class: "help" }, "방금 확인했습니다. 문제가 없습니다.")),
  !why && card.checked_at && h("p", { class: "help" }, `마지막 확인 ${card.checked_at.slice(0, 16).replace("T", " ")}`),
  h("p", { class: "cx-dest" }, card.destination),
  card.model_label && h("p", { class: "help" }, card.model_label === "기본 모델" ? "연결의 기본 모델 사용" : `기본 모델 · ${card.model_label}`),
  details,
  h("p", { class: "help cx-usage" }, usageLine(card)),
  h("div", { class: "cx-limit" }, h("label", { for: `cx-limit-${id}` }, "동시에"), limits),
  h("div", { class: "cx-foot" },
    switchControl({ label: card.enabled ? "켜짐" : "꺼짐", checked: card.enabled, key: `cx-on-${id}`,
      onchange: (next) => patch(id, { enabled: next }) }),
    btn("확인하기", (e) => busy(e.currentTarget, () => check(id)),
      { kind: "small", glyph: "sync", attrs: { "data-key": `cx-check-${id}`, disabled: running || !card.enabled || null,
        "data-tip": "선택 사항입니다. 확인하지 않아도 질문할 수 있습니다." } }),
    btn(card.default ? "기본 연결" : "기본으로 지정", () => patch(id, { default: true }).catch((error) => toast(error.message)),
      { kind: "small", attrs: { "data-key": `cx-default-${id}`, disabled: card.default || null, "aria-pressed": String(card.default) } }),
    hooks?.detail && btn("자세히", () => hooks.detail(id), { kind: "quiet small", attrs: { "data-key": `cx-detail-${id}` } })));
}

function purposeRows(rerender) {
  const on = enabled();
  return PURPOSES.map((name) => {
    const pick = data.purposes?.[name] ?? null;
    const select = h("select", { id: `cx-p-${name}`, "data-key": `cx-p-${name}`, "aria-label": `${data.purpose_labels?.[name] ?? name}에 쓸 연결`,
      onchange: async (e) => {
        const value = e.currentTarget.value;
        const next = !value ? null : { connection: value, model: pick?.connection === value ? pick.model : null,
          effort: pick?.connection === value ? pick.effort : null };
        try {
          await put({ purposes: { [name]: next } });
        } catch (error) {
          toast(error.message);
          rerender();
        }
      } },
    h("option", { value: "", selected: !pick }, "기본 연결 따름"),
    on.map((c) => h("option", { value: c.connection, selected: pick?.connection === c.connection }, c.name || c.label)),
    pick && !on.some((c) => c.connection === pick.connection) && h("option", { value: pick.connection, selected: true },
      `${byId(pick.connection)?.name ?? pick.connection} (꺼짐)`));
    return h("div", { class: "set-row cx-purpose" },
      h("div", { class: "set-label" }, h("label", { class: "label", for: `cx-p-${name}` }, data.purpose_labels?.[name] ?? name)), select);
  });
}

// A missing model list follows the connection order. Once a list is saved, only its enabled rows qualify.
function modelOrder(rerender) {
  const rows = data.model_order, reasons = data.switch_reasons || {};
  const clean = (step) => ({ connection: step.connection, model: step.model || null,
    enabled: step.enabled, unattended: step.unattended, when: step.when });
  const steps = (rows || []).map(clean);
  const button = (label, key, fn, off = false) => btn(label, fn, { kind: "small quiet",
    attrs: { "data-key": `cx-step-${key}`, disabled: off || null } });
  const save = async (next) => {
    try {
      await put({ model_order: next, project: app.state.id || null });
      return true;
    } catch (error) {
      toast(error.message || String(error));
      rerender();
      return false;
    }
  };
  function move(from, to) {
    if (from === to || from == null || to < 0 || to >= steps.length) return;
    const next = [...steps];
    next.splice(to, 0, ...next.splice(from, 1));
    return save(next);
  }
  function edit(index) {
    const prior = steps[index];
    const choices = enabled().filter((c) => c.state !== "blocked");
    if (!choices.length) { toast("사용 가능한 연결을 먼저 켜세요."); return; }
    const model = h("input", { class: "input", type: "text", maxlength: "200", list: "cx-step-models",
      placeholder: "비우면 연결의 기본 모델", "aria-label": "모델 ID", "data-key": "cx-step-model" });
    const options = h("datalist", { id: "cx-step-models" });
    const allow = h("input", { type: "checkbox", checked: prior?.unattended, "data-key": "cx-step-auto" });
    const connection = h("select", { "data-key": "cx-step-connection", "aria-label": "연결", onchange: update },
      choices.map((c) => h("option", { value: c.connection, selected: c.connection === prior?.connection }, c.name || c.label)));
    const list = button("모델 목록 불러오기", "catalog", async () => {
      const id = connection.value;
      const cat = await loadCatalog(id, true);
      if (id !== connection.value) return;
      const models = (cat?.models || []).filter((m) => !m.failed);
      fill(options, models.map((m) => h("option", { value: m.id }, m.name || m.id)));
      if (models.length) model.focus();
      else toast(cat?.reason || "모델 목록을 읽지 못했습니다. 모델 ID를 직접 입력해도 됩니다.");
    });
    function update() {
      const id = connection.value;
      allow.disabled = !!byId(id)?.app;
      if (allow.disabled) allow.checked = false;
      model.disabled = list.disabled = id === "claude_api" || (byId(id)?.app && id !== "claude_code");
      model.value = id === prior?.connection ? prior.model || "" : "";
      fill(options);
    }
    update();
    const boxes = Object.entries(reasons).map(([id, word]) => [id, word,
      h("input", { type: "checkbox", checked: !prior || prior.when.includes(id), "data-key": `cx-step-if-${id}` })]);
    const dialog = openDialog({ title: prior ? "전환 조건 수정" : "전환할 모델 추가",
      body: h("div", { class: "stack" },
        h("label", { class: "stack" }, "연결", connection),
        h("label", { class: "stack" }, "모델 ID", model), options, list,
        h("fieldset", { class: "stack" }, h("legend", null, "이 모델에서 다음 칸으로 넘어가는 조건"),
          boxes.map(([, word, box]) => h("label", { class: "row" }, box, word))),
        h("label", { class: "row" }, allow, "이 모델을 무인 작업의 전환 대상으로 허용"),
        h("p", { class: "help" }, "로그인 실패와 계정 한도는 같은 연결의 다른 모델도 건너뜁니다. 동의하지 않은 연결에는 보내지 않습니다.")),
      footer: [button("취소", "cancel", () => dialog.close()), h("button", { type: "submit", class: "btn primary",
        "data-key": "cx-step-save" }, "저장")],
      onSubmit: async () => {
        const next = [...steps];
        next[index] = { connection: connection.value, model: model.value.trim() || null,
          enabled: prior?.enabled ?? true, unattended: allow.checked, when: boxes.filter(([, , box]) => box.checked).map(([id]) => id) };
        if (await save(next)) dialog.close();
      } });
  }
  const fromTests = async () => {
    try {
      const result = await app.api(`/api/projects/${encodeURIComponent(app.state.id)}/model-fallbacks`);
      if (!result.steps.length) { toast("사용할 연결에서 먼저 ‘확인하기’를 실행하세요."); return; }
      const labels = result.steps.map((s) => [byId(s.connection)?.name || s.connection, s.model].filter(Boolean).join(" · "));
      if (await confirmDialog({ title: "테스트를 통과한 모델로 순서 바꾸기", text: labels.join(" → "), ok: "순서 바꾸기" })) {
        await save(result.steps);
      }
    } catch (error) { toast(error.message || String(error)); }
  };
  let dragging = null;
  return h("div", { class: "stack" }, h("h4", null, "모델별 전환 순서"),
    h("p", { class: "help" }, rows == null ? "모델을 추가하면 아래 목록에 있는 모델로만 전환합니다."
      : "질문에서 고른 모델을 먼저 사용합니다. 실패한 모델은 10분간 쉬고, 다음 칸부터 확인합니다. 끌거나 위아래 버튼으로 순서를 바꾸세요."),
    rows != null && !rows.length && h("p", { class: "help" }, "전환할 모델이 없습니다."),
    h("ol", { class: "cx-steps", "aria-label": "모델별 전환 순서" }, (rows || []).map((row, i) => {
      const name = [byId(row.connection)?.name || row.connection, row.model || "기본 모델"].join(" · ");
      return h("li", { draggable: "true", ondragstart: (e) => { dragging = i; e.dataTransfer.setData("text/plain", String(i)); },
        ondragover: (e) => { if (dragging != null) e.preventDefault(); }, ondragend: () => { dragging = null; },
        ondrop: (e) => { e.preventDefault(); move(dragging, i); dragging = null; } },
        h("div", { class: "stack" }, h("strong", null, name),
          h("span", { class: "help" }, row.remaining ? `쉬는 중 · ${num(row.remaining)}초 남음` : row.reason || "지금 사용 가능")),
        h("div", { class: "row" },
          switchControl({ label: row.enabled ? "켜짐" : "꺼짐", checked: row.enabled, key: `cx-step-on-${i}`,
            onchange: (next) => save(steps.map((s, j) => j === i ? { ...s, enabled: next } : s)) }),
          button("수정", `edit-${i}`, () => edit(i)), button("위로", `up-${i}`, () => move(i, i - 1), !i),
          button("아래로", `down-${i}`, () => move(i, i + 1), i === steps.length - 1),
          button("빼기", `remove-${i}`, () => save(steps.filter((_, j) => j !== i)))));
    })),
    h("div", { class: "row" }, button("모델 추가", "add", () => edit(steps.length)),
      button("테스트 통과 모델로 채우기", "passing", fromTests, !app.state.id),
      rows != null && button("상태 새로고침", "reload", () => load(app)),
      rows != null && button("연결 순서로 돌아가기", "reset", async () => {
        if (await confirmDialog({ title: "모델별 전환 순서 지우기", text: "모델별 조건을 지우고 켜 둔 연결의 순서에 따라 전환합니다.", ok: "연결 순서 사용" })) await save(null);
      })));
}

function orderList(rerender) {
  const ids = (data.order || []).filter((id) => byId(id));
  const move = async (i, by) => {
    const next = [...ids];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    try {
      await put({ order: next });
    } catch (error) {
      toast(error.message);
      rerender();
    }
  };
  return h("ol", { class: "cx-order", "aria-label": "자동 전환 순서" }, ids.map((id, i) => {
    const card = byId(id);
    const name = card.name || card.label;
    return h("li", null, h("span", { class: "cx-order-name" }, name), levelChip(card),
      btn(null, () => move(i, -1), { kind: "quiet iconbtn small", glyph: "up",
        attrs: { "aria-label": `${name} 위로`, "data-key": `cx-up-${id}`, disabled: i === 0 || null } }),
      btn(null, () => move(i, 1), { kind: "quiet iconbtn small", glyph: "down",
        attrs: { "aria-label": `${name} 아래로`, "data-key": `cx-down-${id}`, disabled: i === ids.length - 1 || null } }));
  }));
}

// Optional registrations for running askdb from an external app. The server always selects the CLI and paths.
function registrations(given, labels) {
  const el = h("section", { class: "stack", "aria-label": "외부 앱의 askdb 등록" });
  const busyChecks = new Map();
  const command = (parts) => parts?.map((s) => /\s/.test(s) ? JSON.stringify(s) : s).join(" ") || "등록 없음";
  async function render(startup = false) {
    const id = given.state.id;
    if (!id) { fill(el); return; }
    const base = `/api/projects/${encodeURIComponent(id)}/mcp-registration/`;
    if (busyChecks.has(base)) return busyChecks.get(base);
    async function read(name) {
      const endpoint = base + name;
      const label = labels[name];
      const card = h("article", { class: "stack" });
      try {
        const info = await given.api(endpoint);
        if (given.state.id !== id) return null;
        if (startup && ["moved", "gone", "failed"].includes(info.state)) {
          toast("외부 앱의 askdb 등록을 확인하세요. 설정 › AI 연결에서 경로를 확인할 수 있습니다.", { ms: 8000 });
        }
        const act = async (action) => {
          const target = action === "undo" ? info.before : info.expected;
          const text = [`사용자 범위의 askdb 항목만 바꿉니다. 이 앱에서 선택한 프로젝트 자료를 조회할 수 있게 됩니다.`,
            `현재 등록 · ${command(info.old)}`, `변경 후 · ${command(target)}`].join("\n");
          if (!await confirmDialog({ title: `${label} · askdb 등록 변경`, text, ok: "확인하고 변경" })) return;
          if (given.state.id !== id) return;
          try {
            await given.api(endpoint, "POST", { revision: info.revision, action, agree: true });
            toast("등록 상태를 갱신했습니다.");
          } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
          await render();
        };
        fill(card, h("strong", null, label), h("p", null, info.message),
          info.old && h("p", { class: "help" }, "현재 등록 · ", h("code", null, command(info.old))),
          h("p", { class: "help" }, "이 프로젝트 · ", h("code", null, command(info.expected))),
          h("div", { class: "row" },
            info.can_repair && btn(info.old ? "등록 갱신…" : "등록…", () => act("repair"),
              { kind: "small", attrs: { "data-key": `cx-register-${name}` } }),
            info.can_undo && btn("이전 등록으로 되돌리기…", () => act("undo"),
              { kind: "small quiet", attrs: { "data-key": `cx-undo-${name}` } })));
      } catch (error) {
        if (error.status === 403) return null;
        fill(card, h("p", null, label + " · 등록 정보를 읽지 못했습니다."));
      }
      return card;
    }
    const checking = Promise.all(Object.keys(labels).map(read)).then((cards) => {
      if (given.state.id !== id) return;
      const found = cards.filter(Boolean);
      fill(el, found.length ? [h("h3", null, "외부 앱의 askdb 등록"),
        h("p", { class: "help" }, "외부 앱에서 이 프로젝트를 조회하는 MCP 등록입니다. askdb 안에서만 질문하면 등록할 필요가 없습니다."),
        ...found, btn("등록 다시 확인", () => render(), { kind: "small", attrs: { "data-key": "cx-refresh-registration" } })] : []);
    }).finally(() => busyChecks.delete(base));
    busyChecks.set(base, checking);
    return checking;
  }
  return { el, render };
}

// The cards of the settings page. hooks: { detail(id) } opens the panel of that connection's address, key or login.
export function connectionsCard(given, el, hooks) {
  app = given;
  const grid = h("div", { class: "cx-grid" });
  const rest = h("div", { class: "stack cx-rest" });
  const lead = h("div");
  const registration = registrations(given, hooks.registrationLabels);
  fill(el, lead, grid, rest, registration.el);
  const paint = () => {
    if (!data) {
      fill(lead, loadError ? [callout("crit", h("p", null, `연결 목록을 불러오지 못했습니다. ${loadError.message}`),
        { action: btn("다시 시도", () => load(), { kind: "small" }) })] : h("p", { class: "help" }, "연결 목록을 불러오는 중입니다."));
      fill(grid);
      fill(rest);
      return;
    }
    fill(lead);
    const busyFocus = el.contains(document.activeElement) && document.activeElement.matches("select");
    if (busyFocus) return;  // an open list stays open; the next change repaints
    fill(grid, cards().map((c) => cardView(c, hooks, paint)));
    for (const c of cards()) if (c.checking && !polling.has(c.connection)) watchCheck(c.connection);
    for (const c of cards()) if (opened.has(c.connection) && !catalogs.get(c.connection)) loadCatalog(c.connection);
    const auto = h("input", { type: "checkbox", id: "cx-auto", "data-key": "cx-auto", checked: !!data.auto_switch,
      "aria-describedby": "cx-auto-help",
      onchange: async (e) => {
        try {
          await put({ auto_switch: e.currentTarget.checked });
        } catch (error) {
          toast(error.message);
          paint();
        }
      } });
    fill(rest,
      h("section", { class: "stack", "aria-labelledby": "cx-purposes-h" },
        h("h3", { id: "cx-purposes-h" }, "용도별 연결"),
        h("p", { class: "help" }, "일마다 다른 연결을 쓰게 합니다. 고르지 않으면 기본 연결을 따릅니다."),
        purposeRows(paint)),
      h("section", { class: "stack", "aria-labelledby": "cx-auto-h" },
        h("h3", { id: "cx-auto-h" }, "자동 전환"),
        h("label", { class: "cx-auto", for: "cx-auto" }, auto, h("span", null, "연결이 안 될 때 다른 모델이나 연결로 자동 전환")),
        h("p", { class: "help", id: "cx-auto-help" }, AUTO_SAYS),
        data.model_order == null && [h("h4", null, "순서"),
          h("p", { class: "help" }, ORDER_SAYS), orderList(paint)],
        modelOrder(paint)));
  };
  painters.add(paint);
  paint();
  return { load: () => { registration.render(); return load(app); }, paint, checkRegistration: () => registration.render(true) };
}

// 설정 › 대화: how many questions run at the same time.
export function chatCard(given, el) {
  app = given;
  const paint = () => {
    if (!data) { fill(el, h("p", { class: "help" }, loadError ? `불러오지 못했습니다. ${loadError.message}` : "불러오는 중입니다.")); return; }
    if (el.contains(document.activeElement) && document.activeElement.matches("input")) return;
    const fixed = !!data.max_runs_env;
    const most = data.max_runs_most || 20;
    const input = h("input", { type: "number", id: "cx-max", "data-key": "cx-max", class: "input cx-number", min: "1", max: String(most),
      step: "1", value: String(data.max_runs), disabled: fixed || null, inputmode: "numeric", "aria-describedby": "cx-max-help",
      onchange: async (e) => {
        const n = Number(e.currentTarget.value);
        if (!Number.isInteger(n) || n < 1 || n > most) {
          toast(`1부터 ${most} 사이의 정수를 입력하세요.`);
          paint();
          return;
        }
        try {
          await put({ max_runs: n });
          toast(`동시에 ${n}개까지 실행합니다`);
        } catch (error) {
          toast(error.message);
          paint();
        }
      } });
    fill(el, h("div", { class: "set-row" },
      h("div", { class: "set-label" }, h("label", { class: "label", for: "cx-max" }, "동시에 실행할 수"),
        h("p", { class: "help", id: "cx-max-help" }, fixed
          ? `환경 변수 ASKDB_MAX_ASKS 가 이 값을 정하고 있어 여기서는 바꿀 수 없습니다. (지금 ${data.max_runs}개)`
          : `모든 연결을 합쳐 한꺼번에 답을 만드는 질문의 수입니다. 넘으면 순서대로 기다립니다. 1부터 ${most}까지, 기본 ${most}입니다.`)),
      input));
  };
  painters.add(paint);
  paint();
  return { load: () => load(app), paint };
}

// --- the words of the composer, the running line and the answer ------------------------------------

export const shownName = (conn) => conn?.label || byId(conn?.id)?.name || conn?.id || "";

// "답한 연결: OpenCode · gpt-x" from entry.connection; null for an old entry (it shows what it showed before).
export function answeredBy(entry) {
  const conn = entry?.connection;
  if (!conn || typeof conn !== "object") return null;
  return `답한 연결: ${[shownName(conn), entry.model].filter(Boolean).join(" · ")}`;
}

// "자동 전환: A → B (이유)" when the answer came from another connection than the one first chosen.
export function switchedFrom(entry) {
  const from = entry?.connection?.switched_from;
  if (!from) return null;
  if (from.steps?.length) {
    const trail = from.steps.map((s) => [s.label || s.id, s.model].filter(Boolean).join(" · ") + (s.reason ? ` (${s.reason})` : ""));
    trail.push([shownName(entry.connection), entry.connection.requested_model || entry.model].filter(Boolean).join(" · "));
    return `자동 전환: ${trail.join(" → ")}`;
  }
  return `자동 전환: ${from.label || from.id} → ${shownName(entry.connection)}${from.reason ? ` (${from.reason})` : ""}`;
}

// The running line: "대기 3번째" / "시작 중" and the connection it goes to.
export function queueText(item) {
  const where = item.connection_label || (item.connection && byId(item.connection)?.name) || "";
  const parts = [];
  if (item.phase === "starting") parts.push("시작 중");
  else if (item.phase === "queued" || item.position > 0) parts.push(item.position > 0 ? `대기 ${num(item.position)}번째` : "대기 중");
  if (where && (multi() || item.position > 0)) parts.push(where);
  if (item.backoff_until) parts.push("요청 한도에 걸려 잠시 기다립니다");
  return parts.join(" · ");
}

// A question refused because its connection cannot be used (409 connection_unavailable): the reason in words and
// what can be done: 확인하기, 설정 열기, 다른 연결로 보내기. Nothing is sent to another connection by itself.
// actions: { settings(), again({connection, model}) }
export function refusalNotice(error, actions) {
  const refusal = error.refusal || error.body?.refusal || {};
  const id = refusal.connection;
  const others = refusal.others || [];
  const label = refusal.label || byId(id)?.name || "이 연결";
  return callout("crit", h("p", { class: "message" }, error.message || refusal.reason), {
    head: `${label}으로 보내지 못했습니다`,
    action: h("div", { class: "row" },
      id && btn("확인하기", (e) => busy(e.currentTarget, async () => { await check(id); }), { kind: "small", attrs: { "data-key": "refusal-check" } }),
      btn("설정 열기", () => actions.settings(), { kind: "small", attrs: { "data-key": "refusal-settings" } }),
      others.length > 0 && btn("다른 연결로 보내기", (e) => otherMenu(e.currentTarget, others, actions.again),
        { kind: "small", menu: true, attrs: { "data-key": "refusal-others" } })) });
}

function otherMenu(anchor, others, again) {
  openMenu(anchor, others.map((o) => ({ label: o.label || o.connection, sub: o.model || o.destination, key: `refusal-to-${o.connection}`,
    onSelect: () => again({ connection: o.connection, model: o.model || null }) })));
}

// 이 질문만 다른 연결로…: the connection and model of one question; resolves { connection, model } or null.
export function chooseOnce(given, { current } = {}) {
  app = given;
  return new Promise((resolve) => {
    let picked = null;
    const usable = enabled();
    let connection = (usable.find((c) => c.connection !== current && c.level === "ok") ?? usable[0])?.connection ?? null;
    const modelSlot = h("div", { class: "field" });
    let model = "";
    const paintModels = () => {
      const card = byId(connection);
      const cat = catalogs.get(connection)?.cat;
      if (!card) return fill(modelSlot);
      if (card.app || cat?.app || cat?.supported === false || card.kind === "claude_api") {
        return fill(modelSlot, h("p", { class: "help" }, "이 연결은 앱 자체의 설정에 따라 모델을 정합니다."));
      }
      const list = cat?.models ?? [];
      return fill(modelSlot, h("label", { for: "cx-once-model" }, "모델"),
        h("select", { id: "cx-once-model", "data-key": "cx-once-model", onchange: (e) => { model = e.currentTarget.value; } },
          h("option", { value: "" }, "기본 모델"), list.filter((m) => !m.failed).map((m) => h("option", { value: m.id, selected: m.id === model }, m.id))));
    };
    const choose = () => { model = ""; loadCatalog(connection).then(paintModels); paintModels(); };
    const ok = h("button", { type: "submit", class: "btn primary", "data-key": "cx-once-ok" }, "이 질문 보내기");
    const dialog = openDialog({
      title: "이 질문만 다른 연결로",
      body: [h("p", { class: "help" }, "고른 연결은 이 질문 한 번에만 쓰입니다. 대화의 연결은 바뀌지 않습니다."),
        h("fieldset", { class: "options-list cx-once" }, h("legend", { class: "sr" }, "연결"), usable.map((c) => h("label", { class: "option" },
          h("input", { type: "radio", name: "cx-once", value: c.connection, checked: c.connection === connection || null, disabled: c.level !== "ok" || null,
            "data-key": `cx-once-${c.connection}`, onchange: () => { connection = c.connection; choose(); } }),
          h("span", { class: "text" }, h("b", null, c.name || c.label), h("span", { class: "line" }, c.level === "ok" ? c.destination : (c.reason || c.level_chip))),
          h("span", { class: "tags" }, levelChip(c))))),
        modelSlot],
      footer: [btn("취소", () => dialog.close()), ok],
      onSubmit: () => { if (!connection) return; picked = { connection, model: model || null }; dialog.close(); },
      onClose: () => resolve(picked),
    });
    if (connection) choose();
  });
}
