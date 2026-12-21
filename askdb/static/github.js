// GitHub 이슈·PR·프로젝트: the section of a GitHub source on 자료 that switches on what is read from the GitHub API,
// keeps the read-only token, and shows how a fetch stands (design-github-api §4). The product only reads from GitHub.
import { h, icon, fill, btn, busy, callout, confirmDialog, iconButton, num, openMenu, seconds, summary, switchControl, toast,
  when } from "./ui.js";

const TITLE = "GitHub 이슈·PR·프로젝트";
const POLL = 2000;  // ms between two reads while a fetch runs; none otherwise
const NO_TOKEN = "토큰 없이도 공개 저장소의 이슈는 읽습니다 · 시간당 60회 제한";
const RECIPE = "fine-grained token: Repository permissions: Metadata read, Issues read, Pull requests read; "
  + "Account/Organization permissions: Projects read";
const NEVER_WRITES = "이 앱은 GitHub에 아무것도 쓰지 않습니다 (읽기 요청만 보냅니다).";
const WRITE_HEAD = "이 토큰은 쓰기 권한이 있습니다. 읽기 전용 토큰을 쓰세요";
const WRITE_ASK = "이 앱은 읽기만 하지만, 쓰기 권한이 있는 토큰을 PC에 보관하게 됩니다.";
const UNKNOWN_SCOPES = "권한 범위를 확인할 수 없는 토큰입니다 (fine-grained). 읽기 권한만 주었는지 확인하세요.";
const DELETION = "지워지거나 옮겨진 이슈는 최대 7일 뒤 전체 확인 때 사라집니다";
const AFTER = "가져온 내용은 다음 동기화부터 질문에 쓰입니다";
const ENTERPRISE = "GitHub Enterprise 서버라면 켤 수 있습니다";
const NO_PROJECTS = "토큰이 있어야 프로젝트를 읽습니다";
// kind of an error row -> its words (anything else shows the server's own, already cleaned, text)
const ERRORS = {
  auth: "토큰이 올바르지 않습니다", forbidden: "IP/SSO 승인 필요 또는 한도", sso: "SSO 승인이 필요합니다",
  not_found: "저장소 없음 또는 권한 없음", network: "GitHub에 연결하지 못했습니다 (프록시·인증서는 설정 › 네트워크)",
  redirect: "다른 주소로 넘어가 중단했습니다",
};
// state -> [word, tone, glyph]
const STATES = {
  idle: ["준비됨", "good", "tick"], never: ["가져오기 전", "", "clock"], running: ["가져오는 중", "info", null],
  limited: ["한도 도달", "warn", "clock"], auth: ["토큰 확인 필요", "crit", "lock"], sso: ["SSO 승인 필요", "warn", "lock"],
  partial: ["일부만 가져옴", "warn", "stop"], failed: ["실패", "crit", "warn"], write_scopes: ["쓰기 권한 토큰", "warn", "warn"], off: ["꺼짐", "", "stop"],
};
const PHASES = { issues: "이슈", comments: "댓글", projects: "프로젝트", render: "문서 만드는 중" };
const SWITCHES = [["issues", "이슈"], ["pulls", "PR"], ["projects", "프로젝트"], ["comments", "댓글 포함"], ["releases", "릴리스"]];

let app = null;
const controllers = new Map();  // `${project}|${source}` -> the section; it outlives the card that shows it

export function init(given) { app = given; }

// Stops every read and forgets the sections (a project was left or reloaded).
export function reset() {
  for (const c of controllers.values()) { clearTimeout(c.timer); c.gone = true; }
  controllers.clear();
}

const clock = new Intl.DateTimeFormat("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false });

// "14:30", with the day when it is not today.
function clockAt(epoch) {
  const date = new Date(epoch * 1000);
  if (Number.isNaN(date.getTime())) return "";
  return date.toDateString() === new Date().toDateString() ? clock.format(date) : when(date.toISOString());
}

// --- the section of one source -------------------------------------------------------------------

function controllerOf(name) {
  const key = `${app.base()}|${name}`;
  let c = controllers.get(key);
  if (!c) {
    c = { name, url: `${app.base()}/sources/${encodeURIComponent(name)}/github`, data: null, error: null, loading: false,
      timer: null, gone: false, changing: false, shape: "", seen: "", spoken: "" };
    c.token = h("input", { type: "password", class: "input gh-token-input", autocomplete: "off", spellcheck: "false",
      autocapitalize: "off", "aria-label": "읽기 전용 토큰", placeholder: "github_pat_… 또는 ghp_…",
      "data-key": `gh-token-${name}` });
    c.live = h("p", { class: "sr", role: "status", "aria-live": "polite" });
    c.settingsBox = h("div", { class: "gh-settings" });
    c.statusBox = h("div", { class: "gh-status" });
    c.node = h("section", { class: "gh", "aria-label": TITLE }, h("h3", { class: "gh-title" }, TITLE),
      c.settingsBox, c.statusBox, c.live);
    controllers.set(key, c);
  }
  return c;
}

// Shows the section of `source` (a GitHub source) in `container`; the card is built again whenever the list
// repaints, so the section is kept and moved: a token being typed and the timer stay as they are.
export function mount(container, source) {
  const c = controllerOf(source.name);
  const active = document.activeElement;
  const had = active && c.node.contains(active) ? active : null;
  container.append(c.node);
  if (had) queueMicrotask(() => { if (had.isConnected && document.activeElement !== had) had.focus({ preventScroll: true }); });
  if (!c.data && !c.loading) { paint(c); load(c); } else if (!c.timer && !c.loading) load(c);
}

async function load(c) {
  if (c.loading) return;
  c.loading = true;
  try {
    c.data = await app.api(c.url);
    c.error = null;
  } catch (error) {
    c.error = error;
  } finally {
    c.loading = false;
  }
  if (c.gone) return;
  paint(c);
  schedule(c);
}

// On screen: in the page, and not inside a view that is hidden.
const shown = (c) => c.node.isConnected && c.node.getClientRects().length > 0;

// A read every 2 s while a fetch runs; none otherwise, none once the card is gone and none in a hidden window.
function schedule(c) {
  clearTimeout(c.timer);
  c.timer = null;
  if (c.gone || !shown(c) || c.data?.state !== "running") return;
  c.timer = setTimeout(() => {
    c.timer = null;
    if (c.gone || !shown(c)) return;
    if (document.visibilityState !== "visible") schedule(c);
    else load(c);
  }, POLL);
}

const send = (c, path, method, body) => app.api(`${c.url}${path}`, method, body === undefined ? {} : body);

// Runs a change; whatever the server answers becomes the new state.
async function act(c, work) {
  try {
    const answer = await work();
    if (answer && typeof answer === "object" && "state" in answer) { c.data = answer; c.error = null; }
  } catch (error) {
    app.fail(error);
  }
  if (c.gone) return;
  await load(c);
}

// --- painting -------------------------------------------------------------------------------------

function paint(c) {
  const { data } = c;
  if (!data) {
    c.node.hidden = false;
    fill(c.settingsBox);
    fill(c.statusBox, c.error
      ? callout("crit", h("p", { class: "message" }, c.error.message), { head: `${TITLE} 상태를 불러오지 못했습니다.`,
        action: btn("다시 시도", () => load(c), { kind: "small", attrs: { "data-key": `gh-retry-${c.name}` } }) })
      : h("p", { class: "small muted", role: "status" }, "불러오는 중…"));
    return;
  }
  if (data.available === false) { c.node.hidden = true; return; }
  c.node.hidden = false;
  // The settings part is drawn again only when it changed, so that a token being typed is never lost.
  const shape = JSON.stringify([data.settings, data.effective, data.token, data.enterprise, data.host, data.state === "write_scopes",
    data.state === "auth", data.state === "sso", c.changing]);
  if (shape !== c.shape) {
    c.shape = shape;
    const had = c.settingsBox.contains(document.activeElement) ? document.activeElement : null;
    paintSettings(c);
    if (had && !had.isConnected && had === c.token) c.token.focus({ preventScroll: true });
  }
  const seen = JSON.stringify([data.state, data.counts, data.last_sync, data.complete, data.pending_ingest, data.limited_until,
    data.progress, data.errors, data.settings, data.effective]);
  if (seen !== c.seen) { c.seen = seen; paintStatus(c); }
  say(c);
}

// The polite live region speaks when the state or its error changes, not on every progress tick.
function say(c) {
  const { data } = c;
  const error = (data.errors || [])[0];
  const word = (STATES[data.state] || STATES.idle)[0] + (error ? ` · ${errorText(error)}` : "");
  if (word === c.spoken) return;
  const first = !c.spoken;
  c.spoken = word;
  if (!first) fill(c.live, `${TITLE}: ${word}`);
}

const errorText = (error) => ERRORS[error.kind] || error.text || "알 수 없는 오류";

function enabled(data) {
  const { settings = {}, effective = {} } = data;
  return ["issues", "pulls", "projects", "releases"].some((key) => (key in effective ? effective[key] : settings[key]));
}

// --- settings: switches and the token -------------------------------------------------------------

async function save(c, key, value) {
  const settings = { ...c.data.settings, [key]: value };
  if (!Object.values(settings).some(Boolean) && (c.data.counts?.issues || c.data.counts?.pulls || c.data.counts?.projects)) {
    const yes = await confirmDialog({ title: "가져온 문서를 지울까요?",
      text: "모두 끄면 이 저장소에서 가져온 이슈·PR·프로젝트 문서를 지웁니다. 다시 켜면 처음부터 가져옵니다. GitHub의 내용은 바뀌지 않습니다.",
      ok: "모두 끄고 지우기", danger: true });
    if (!yes) return false;
  }
  c.data = await send(c, "", "PUT", { github: settings });
  paint(c);
  schedule(c);
  return true;
}

function switches(c) {
  const { data } = c;
  const hasToken = !!data.token?.present;
  const list = SWITCHES.map(([key, label]) => {
    const locked = key === "projects" && !hasToken;
    const checked = !locked && (key in (data.effective || {}) ? !!data.effective[key] : !!data.settings?.[key]);
    return h("li", { class: "gh-switch" }, switchControl({ label, checked, disabled: locked, key: `gh-${key}-${c.name}`,
      describedby: locked ? `gh-noproj-${c.name}` : null,
      onchange: async (next, element) => { if (!(await save(c, key, next))) element.setChecked(!next); } }));
  });
  return h("ul", { class: "gh-switches" }, list);
}

function tokenBlock(c) {
  const { data } = c;
  const token = data.token || {};
  const key = (what) => `gh-${what}-${c.name}`;
  const field = () => h("form", { class: "gh-token-form", novalidate: "", onsubmit: (e) => { e.preventDefault(); saveToken(c, e.currentTarget); } },
    h("div", { class: "field" }, h("label", { for: `gh-token-field-${c.name}` }, "읽기 전용 토큰"), c.token),
    h("div", { class: "gh-acts" },
      h("button", { type: "submit", class: "btn primary small", "data-key": key("token-save") }, "저장"),
      token.present && btn("취소", () => { c.token.value = ""; c.changing = false; paint(c); }, { kind: "small", attrs: { "data-key": key("token-cancel") } })));
  c.token.id = `gh-token-field-${c.name}`;
  if (!token.present || c.changing) return field();
  const kind = { classic: "classic 토큰", fine: "fine-grained 토큰" }[token.kind];
  return h("div", { class: "gh-token" },
    h("p", { class: "gh-label" }, "읽기 전용 토큰"),
    h("div", { class: "gh-token-row" },
      h("span", { class: "chip good" }, icon("tick"), `저장됨 · ····${token.last4 || ""}`),
      kind && h("span", { class: "small muted" }, kind),
      h("span", { class: "gh-acts" },
        btn("바꾸기", () => { c.changing = true; paint(c); c.token.focus(); }, { kind: "small", attrs: { "data-key": key("token-change") } }),
        btn("지우기", () => removeToken(c), { kind: "small", attrs: { "data-key": key("token-drop") } }))),
    token.shared_with > 1 && h("p", { class: "small muted" }, `이 서버(${data.host})의 저장소 ${num(token.shared_with)}곳에 함께 쓰입니다`),
    token.write && token.write_confirmed && h("p", { class: "small muted warn-text" }, icon("warn"),
      h("span", null, "쓰기 권한이 있는 토큰이지만 확인하고 쓰는 중입니다. 이 앱은 읽기만 합니다.")));
}

async function saveToken(c, form) {
  const value = c.token.value;
  const submit = form.querySelector("button[type=submit]");
  if (!value.trim()) { c.token.focus(); toast("토큰을 입력하세요."); return; }
  try {
    await busy(submit, async () => {
      try {
        c.data = await send(c, "/token", "PUT", { token: value });
      } finally {
        c.token.value = "";  // never kept on the page, whatever the answer
      }
    });
    c.changing = false;
    c.error = null;
    paint(c);
    toast("토큰을 저장했습니다.");
  } catch (error) {
    app.fail(error);
  }
}

async function removeToken(c) {
  const shared = c.data.token?.shared_with > 1;
  const yes = await confirmDialog({ title: "저장된 토큰을 지울까요?",
    text: shared ? `이 서버(${c.data.host})의 저장소 ${num(c.data.token.shared_with)}곳이 같은 토큰을 씁니다. 지우면 모두 토큰 없이 읽습니다.`
      : "지운 뒤에는 토큰 없이 공개 저장소의 이슈만 읽습니다. 프로젝트는 읽지 못합니다.",
    ok: "토큰 지우기", danger: true });
  if (yes) await act(c, () => send(c, "/token", "DELETE"));
}

async function confirmWrite(c) {
  const yes = await confirmDialog({ title: "쓰기 권한이 있는 토큰을 그대로 쓸까요?", text: WRITE_ASK, ok: "그래도 이 토큰 사용", danger: true });
  if (yes) await act(c, () => send(c, "/confirm-write-token", "POST", { confirm: true }));
}

function paintSettings(c) {
  const { data } = c;
  const token = data.token || {};
  const key = (what) => `gh-${what}-${c.name}`;
  const scopes = (token.scopes || []).filter(Boolean);
  const unknown = token.present && !token.write && token.scopes == null && token.kind !== "classic";
  fill(c.settingsBox,
    data.enterprise && !enabled(data) && h("p", { class: "small muted" }, ENTERPRISE),
    switches(c),
    !token.present && h("p", { class: "small muted" }, NO_TOKEN),
    !token.present && h("p", { class: "small muted", id: `gh-noproj-${c.name}` }, NO_PROJECTS),
    data.state === "write_scopes" && callout("warn", [
      h("p", null, "쓰기 권한이 있는 범위:"),
      scopes.length > 0 && h("ul", { class: "gh-scopes" }, scopes.map((scope) => h("li", null, h("code", null, scope)))),
    ], { head: WRITE_HEAD, role: "alert", action: h("div", { class: "gh-acts" },
      btn("토큰 바꾸기", () => { c.changing = true; paint(c); c.token.focus(); }, { kind: "primary small", attrs: { "data-key": key("write-change") } }),
      btn("그래도 이 토큰 사용", () => confirmWrite(c), { kind: "small", attrs: { "data-key": key("write-keep") } })) }),
    tokenBlock(c),
    unknown && data.state !== "write_scopes" && h("p", { class: "small muted" }, UNKNOWN_SCOPES),
    h("details", { class: "gh-guide" }, summary("토큰 만드는 법", { "data-key": key("guide") }),
      h("p", { class: "small" }, RECIPE), h("p", { class: "small" }, NEVER_WRITES)));
}

// --- status ----------------------------------------------------------------------------------------

function paintStatus(c) {
  const { data } = c;
  const state = enabled(data) ? data.state || "idle" : "off";
  const counts = data.counts || {};
  const never = !data.last_sync && !(counts.issues || counts.pulls || counts.projects);
  const [word, tone, glyph] = STATES[never && state === "idle" ? "never" : state === "idle" && data.complete === false ? "partial" : state] || STATES.idle;
  const key = (what) => `gh-${what}-${c.name}`;
  const parts = [`이슈 ${num(counts.issues || 0)}`, `PR ${num(counts.pulls || 0)}`, `프로젝트 ${num(counts.projects || 0)}`];
  let text;
  let bar = null;
  if (state === "off") {
    text = "가져올 항목이 꺼져 있습니다.";
  } else if (state === "running") {
    const p = data.progress || {};
    const phase = PHASES[p.phase] || "";
    const done = typeof p.done === "number" ? num(p.done) : "";
    const total = typeof p.total === "number" && p.total > 0 ? ` / ${num(p.total)}` : "";
    text = ["가져오는 중", phase && done ? `${phase} ${done}${total}` : phase,
      typeof p.eta_s === "number" ? `약 ${seconds(p.eta_s)} 남음` : ""].filter(Boolean).join(" · ");
    bar = h("progress", { max: "100", "aria-label": "GitHub 가져오기 진행" });  // without a value it moves back and forth
    if (typeof p.total === "number" && p.total > 0 && typeof p.done === "number") bar.value = Math.min(100, p.done / p.total * 100);
  } else if (state === "limited") {
    text = `한도 도달 · ${data.limited_until ? `${clockAt(data.limited_until)}에 이어서` : "잠시 뒤 이어서"}`;
  } else {
    text = never ? "아직 가져오지 않았습니다"
      : [...parts, data.last_sync ? `마지막 동기화 ${when(data.last_sync)}` : "아직 끝까지 가져오지 않았습니다"].filter(Boolean).join(" · ");
  }
  const quiet = state === "running";
  const rows = (data.errors || []).map((error) => h("p", { class: "gh-error" }, icon("warn"), h("span", null, errorText(error))));
  if (!rows.length && state === "auth") rows.push(h("p", { class: "gh-error" }, icon("warn"), h("span", null, ERRORS.auth)));
  if (!rows.length && state === "sso") rows.push(h("p", { class: "gh-error" }, icon("warn"), h("span", null, ERRORS.sso)));
  const fetch = (full) => act(c, async () => {
    await send(c, "/fetch", "POST", { full });
    toast(full ? "전체를 다시 확인합니다." : "가져오기를 시작했습니다.");
  });
  const lost = state === "auth" || state === "sso";  // no request goes out with this token until it is replaced
  const idle = state !== "running" && state !== "off" && state !== "write_scopes" && !lost;
  const acts = lost ? [btn("토큰 바꾸기", () => { c.changing = true; paint(c); c.token.focus(); },
    { kind: "primary small", attrs: { "data-key": key("lost-change") } })]
    : state === "running"
    ? [btn("중지", (e) => busy(e.currentTarget, () => act(c, () => send(c, "/stop", "POST"))), { kind: "small", attrs: { "data-key": key("stop") } })]
    : idle ? [btn("지금 가져오기", (e) => busy(e.currentTarget, () => fetch(false)), { kind: "primary small",
      attrs: { "data-key": key("fetch"), disabled: state === "limited" ? "" : null, title: state === "limited" ? "한도가 풀린 뒤에 누를 수 있습니다" : null } }),
      iconButton("more", "가져오기 더 보기", (e) => openMenu(e.currentTarget, [
        { label: "전체 다시 확인", sub: "처음부터 모두 다시 읽고, 지워진 이슈를 정리합니다", key: key("full"), onSelect: () => fetch(true) }]),
      { cls: "small" })] : [];
  fill(c.statusBox,
    h("p", { class: "gh-label" }, "동기화 상태"),
    h("div", { class: "gh-line" }, h("span", { class: `chip ${tone}`.trim() },
      state === "running" ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(glyph), word),
    h("span", { class: "gh-text num" }, text), h("span", { class: "gh-acts" }, acts)),
    bar,
    rows.length > 0 && h("div", { class: `gh-errors${quiet ? " quiet" : ""}` }, rows),
    data.pending_ingest && h("p", { class: "small muted" }, AFTER),
    state !== "off" && (counts.issues > 0 || counts.pulls > 0) && h("p", { class: "small muted" }, DELETION));
}
