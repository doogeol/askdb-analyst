// The bar under the composer: which model and which reasoning level this conversation asks with
// (design-model-picker §2). The conversation's choice lives in its node (`model`, `effort`); a
// conversation not yet made keeps it in the tab until the question goes (ask.js does that).
// The catalog (GET /api/models) is read once per page and again when the question view is entered;
// nothing here ever waits for it before a question is sent.
import { h, icon, fill, btn, callout, busy, toast, searchBox, windowChip } from "./ui.js";
import * as connections from "./connections.js";
import { modelHint, counts as koguardCounts } from "./koguard.js";

// The labels of the levels OpenCode may report; anything else is shown as itself (M9).
export const EFFORTS = { minimal: "최소", low: "낮음", medium: "보통", high: "높음", xhigh: "매우 높음", max: "최대" };
export const effortLabel = (id) => EFFORTS[id] ?? id;
// The second line of a level in the menu (design §5.9); a level not listed here has none.
const WHY = { minimal: "추론을 거의 하지 않습니다", low: "가장 빠름 · 간단한 조회", medium: "대부분의 질문",
  high: "여러 단계 분석 · 더 느림", xhigh: "더 꼼꼼함 · 더 느리고 비용이 큼", max: "가장 꼼꼼함 · 가장 느리고 비용이 큼" };

const SEARCH_FROM = 8;  // more models than this get a search field
const STALE = 20_000;  // ms after which entering the question view reads the catalog again, quietly
const NOT_TESTED = "이 모델은 연결 확인에 실패했습니다";
const NO_LEVELS = "이 모델은 추론 강도 단계를 알려 주지 않습니다.";
const LEVELS_UNKNOWN = "OpenCode가 단계 목록을 알려 주지 않아 고를 수 없습니다.";
const NO_DEFAULT = "기본 모델을 알 수 없어 추론 강도를 고를 수 없습니다. 모델을 고르세요.";
const NO_EFFORT_TIP = "이 모델은 추론 강도를 고를 수 없습니다";

let popSeq = 0;  // shared, so that the ids of two open lists never meet
const made = [];  // every picker made by create() (one per composer); each keeps its own catalog, so none waits on another
// A setting or proof changed (settings.js): the next visit to the question view reads the catalog again.
export function stale() { for (const one of made) one.stale(); }
export const isOpen = () => made.some((one) => one.isOpen());  // a list is open in any composer
export const hasLevels = (id) => made[0]?.hasLevels(id) ?? null;

// A passing test made a connection and model the default of new conversations (there was no usable one).
export function savedToast(given, saved) {
  toast(`${saved.label} · ${saved.model_label}을(를) 기본으로 저장했습니다`,
    { action: { label: "바꾸기", onclick: () => given.go("settings") } });
}

// One model bar for one composer: `bar` is the control row and the notice under it; ask.js adds attach, scope and
// send to `row`. Returns { bar, row, paint, reset, warm, stale, isOpen, hasLevels, unavailable, closePop }.
// hooks: { choice() -> {model, effort}, choose(change) (throws), repaint(), answering() }
export function create(app, hooks) {
let bar = null, row = null;
let modelButton, plainModel, effortButton, notice;
let catalog = null, loadedAt = 0, loading = null, loadError = null, turn = 0;
let catalogFor = null, connectionsAt = 0;  // with several connections on: whose catalog `catalog` is
let open = null;  // { kind, box, button, off, search, field, list, status, foot, problem, options, active, sheet }
let trial = null;  // the connection test asked for from here: { model, running, steps, error }
let polling = null;

// The controls of the composer's row (design §5.9): two chips with 1 px --line-btn edges, same height as the
// scope chip next to them. The row keeps its shape whichever model is chosen: the level chip disables, it
// does not leave.
function init() {
  const button = (kind, label) => h("button", { type: "button", class: `btn quiet small cbtn mp-btn mp-${kind}`, "data-key": `pick-${kind}`,
    "aria-haspopup": "listbox", "aria-expanded": "false", "aria-label": label,
    onclick: () => toggle(kind),
    onkeydown: (e) => {  // Down opens the list from the chip, as Enter and Space do
      if (e.key === "ArrowDown" && !open && e.currentTarget.getAttribute("aria-disabled") !== "true") { e.preventDefault(); toggle(kind); }
    } },
  icon(kind === "model" ? "cpu" : "gauge"),
  kind === "model" ? h("span", { class: "mp-text" })
    : h("span", { class: "mp-text" }, h("span", { class: "mp-lbl" }, "추론: "), h("span", { class: "mp-val" })),
  icon("chev-down", "chev"));
  modelButton = button("model", "모델 선택");
  effortButton = button("effort", "추론 강도 선택");
  effortButton.setAttribute("aria-haspopup", "menu");
  // One model only: nothing to choose, so the chip is plain text with no chevron (design §5.9).
  plainModel = h("span", { class: "btn quiet small cbtn mp-btn mp-model mp-plain", hidden: true },
    icon("cpu"), h("span", { class: "mp-text" }));
  row = h("div", { class: "mp-row" }, modelButton, plainModel, effortButton);
  notice = h("div", { class: "mp-notice", "aria-live": "polite" });
  bar = h("div", { class: "composer-bar", hidden: true }, row, notice);
  // A connection was turned on or off, or a list came in: the chips and an open list say it.
  connections.watch(() => { if (!bar) return; paint(!bar.hidden); render(); });
}

function reset() {
  closePop(false);
  clearTimeout(polling);
  polling = null;
  trial = null;
  catalog = null;
  loading = null;
  loadError = null;
  turn += 1;
}

function stale() { loadedAt = 0; connectionsAt = 0; }

// Only with more than one connection turned on does the picker name connections; with one it is as it always was.
const multi = () => connections.multi();
const currentId = () => hooks.choice().connection || connections.defaultCard()?.connection || null;
const currentCard = () => connections.byId(currentId());

const isOpen = () => !!open;

// The API connection takes neither a model nor a level here: nothing is shown.
// Only connections advertising per-request effort accept an override, including a typed model ID.
const appLevels = () => catalog?.app && catalog.app_efforts?.length
  && (!multi() || catalogFor === currentId()) ? catalog.app_efforts : null;
const visibleEffort = () => {
  const { effort } = hooks.choice();
  return appLevels() && !appLevels().includes(effort) ? null : effort;
};
const appList = () => !!app.state.status?.ai?.model_list || !!(catalog?.app && catalog.supported);
const hidden = () => !multi() && (app.state.status?.ai?.backend === "claude_api" || catalog?.backend === "claude_api"
  || ((!!app.state.status?.ai?.app || !!catalog?.app) && !appList()));

// The direct connection shows the level control only when the chosen (or default) model has levels;
// without any it has no level concept at all, so the chip is not shown (OpenCode keeps it, disabled).
const noLevelsHere = () => {
  if (appLevels()) return false;
  if (multi()) {
    const card = currentCard();
    if (card?.app || card?.kind === "claude_api") return true;
    if (card?.kind !== "direct") return false;
  }
  if (!multi() && appList()) return true;
  if (!multi() && (catalog?.backend ?? app.state.status?.ai?.backend) !== "direct") return false;
  if (!catalog?.supported) return true;
  const id = hooks.choice().model ?? catalog.default?.resolved;
  const found = id && modelOf(id);
  return !found || !found.variants?.length;
};

// --- the catalog ----------------------------------------------------------------------------------

function load(refresh = false) {
  if (loading && !refresh) return loading;
  const mine = ++turn;
  const where = multi() && currentId() ? `/api/connections/${currentId()}/models` : "/api/models";
  const target = multi() ? currentId() : null;
  if (catalogFor !== target) catalog = null;
  catalogFor = target;
  const work = app.api(`${where}${refresh ? "?refresh=1" : ""}`).then((data) => {
    if (mine !== turn) return;
    catalog = data;
    loadedAt = Date.now();
    loadError = null;
  }, (error) => {
    if (mine === turn) loadError = error;
  }).finally(() => {
    if (mine !== turn) return;
    loading = null;
    paint();
    render();
    hooks.repaint();
  });
  loading = work;
  return work;
}

// Quietly, when the question view is entered: a changed setting or proof shows up.
function warm() {
  if (!app.state.status || hidden()) return;
  if (Date.now() - connectionsAt > STALE) { connectionsAt = Date.now(); connections.load(app); }
  if (!catalog || (multi() && catalogFor !== currentId()) || Date.now() - loadedAt > STALE) load();
}

const modelOf = (id) => catalog?.models.find((m) => m.id === id) ?? null;

// The background connection check of the connection in use is running (status.ai.proof).
const checking = () => app.state.status?.ai?.proof === "checking";

// Checked first (확인됨), then not checked (usable all the same: no test is needed before asking), then failed
// (not selectable); the listed order within.
const ORDER = (m) => (m.proven ? 0 : m.failed ? 2 : 1);

// What the effort button can offer for the model in use: { variants } or { reason }.
function levels() {
  if (!catalog) return { variants: null, pending: true };
  if (!catalog.supported) return { reason: catalog.reason };
  if (appLevels()) return { variants: appLevels() };
  const { model } = hooks.choice();
  const id = model ?? catalog.default.resolved;
  if (!id) return { reason: NO_DEFAULT };
  const found = modelOf(id);
  if (!catalog.variants_known || !found || found.variants == null) return { reason: LEVELS_UNKNOWN };
  if (!found.variants.length) return { reason: NO_LEVELS };
  return { variants: found.variants };
}

// --- the chips ----------------------------------------------------------------------------------------

const modelText = () => {
  const { model } = hooks.choice();
  if (multi()) {  // "연결 · 모델"
    const card = currentCard();
    const name = card?.name || card?.label || "연결";
    if (card?.kind === "claude_api" || (card?.app && !(catalog?.app && catalog.supported && catalogFor === currentId()))) return name;
    const resolved = catalog?.default?.resolved;
    return `${name} · ${model || (resolved ? `기본 · ${resolved}` : "기본 모델")}`;
  }
  if (model) return model;
  const resolved = catalog?.default.resolved;
  return resolved ? `기본 · ${resolved}` : "기본 모델";
};

// True when the model has reasoning levels; null when that is not known (no catalog yet, or a model not in it).
function hasLevels(id) {
  const found = id && catalog?.supported ? modelOf(id) : null;
  return found && found.variants != null ? found.variants.length > 0 : null;
}

// A chosen model the catalog no longer offers: the chip says so and a question waits for another choice.
// Not claimed while the list is missing or came from a failed read.
const unavailable = () => {
  const { model } = hooks.choice();
  if (catalog?.app) return false;  // an app takes any ID of the right spelling: the program says if the account has no such model
  return !!model && !!catalog?.supported && !catalog.error && catalog.models.length > 0 && !modelOf(model);
};

const slot = (button) => button.querySelector(".mp-val") || button.querySelector(".mp-text");

function paint(visible = true) {
  const off = !visible || !app.state.status;
  bar.hidden = off;
  if (off) {
    closePop(false);
    notice.replaceChildren();
    return;
  }
  // No model and no level to choose on the API connection: the row keeps attach, scope and send.
  const none = hidden();
  modelButton.hidden = plainModel.hidden = effortButton.hidden = none;
  if (none) {
    closePop(false);
    notice.replaceChildren();
    return;
  }
  const { model } = hooks.choice();
  const effort = visibleEffort();
  const gone = unavailable();
  const text = gone ? `${model} · 사용할 수 없음` : modelText();
  const unsupported = !!catalog && !catalog.supported && !multi();
  if (multi() && catalogFor !== currentId() && !loading && !hidden()) load();  // the chat moved to another connection
  const set = (button, value, tip, label, disabled) => {
    const span = slot(button);
    if (span.textContent !== value) span.textContent = value;
    button.setAttribute("data-tip", tip);
    button.setAttribute("aria-label", label);
    if (disabled) button.setAttribute("aria-disabled", "true");
    else button.removeAttribute("aria-disabled");
  };
  const single = !multi() && !!catalog?.supported && catalog.models.length === 1 && (!model || model === catalog.models[0].id);
  modelButton.hidden = single;
  plainModel.hidden = !single;
  set(modelButton, text, gone ? "이 모델은 지금 쓸 수 없습니다. 다른 모델을 고르세요" : `모델: ${text}`,
    `${text}, 모델 선택`, unsupported);
  modelButton.classList.toggle("gone", gone);
  modelButton.firstChild.firstChild?.setAttribute("href", gone ? "#i-warn" : "#i-cpu");
  slot(plainModel).textContent = text;
  plainModel.setAttribute("data-tip", `모델: ${text}`);
  const noLevels = noLevelsHere();
  effortButton.hidden = noLevels;
  if (noLevels && open?.kind === "effort") closePop(false);
  const level = levels();
  // No level to choose (the model reports none, or the list does not say): the chip says 없음 and is disabled.
  const without = !!level.reason;
  const inherited = appLevels() && catalog.default_effort;
  const word = effort ? effortLabel(effort) : without ? "없음" : inherited ? `${effortLabel(inherited)} · 기본` : "자동";
  const raw = effort ? `추론 강도: ${effortLabel(effort)} (${effort})` : `추론 강도: ${word}`;
  const why = level.reason ? NO_EFFORT_TIP : raw;  // the reason itself is in the list the chip still opens
  set(effortButton, word, why, `추론: ${word}, 추론 강도 선택`, without);
  effortButton.classList.toggle("mp-none", without && !effort);
  paintNotice();
}

// --- the popovers (the .pop surface of app.css; here the listbox is driven by aria-activedescendant) -----

function toggle(kind) {
  if (open?.kind === kind) {
    closePop(true);
    return;
  }
  closePop(false);
  const button = kind === "model" ? modelButton : effortButton;
  const sheet = app.state.mode === "app";
  const id = `mp${++popSeq}`;
  const box = h("div", { class: `pop mp-pop mp-pop-${kind}${sheet ? " sheet" : ""}`, id, tabindex: "-1" },
    h("div", { class: "pop-head" }, kind === "model" ? "모델" : "추론 강도"));
  const state = { kind, box, button, id, sheet, off: new AbortController(), problem: null, options: [], active: -1 };
  state.list = h("div", { class: "pop-list mp-list", id: `${id}-list`, tabindex: "0",
    role: kind === "model" ? "listbox" : "menu", "aria-label": kind === "model" ? "모델 목록" : "추론 강도 단계" });
  if (kind === "model") {
    state.field = searchBox({ label: "모델 찾기", placeholder: "모델 찾기", key: "model-search", escape: false, oninput: render,
      attrs: { role: "combobox", "aria-expanded": "true", "aria-controls": `${id}-list`, "aria-autocomplete": "list" } });
    state.field.hidden = true;
    state.search = state.field.input;
    state.holder = h("div", { class: "pop-search" }, state.field);
    box.append(state.holder);
  }
  state.foot = h("div", { class: "pop-foot" });
  state.status = h("div", { class: "pop-status", role: "status" });
  box.append(state.status, state.list, state.foot);
  document.body.append(box);
  open = state;
  button.setAttribute("aria-expanded", "true");
  button.setAttribute("aria-controls", `${id}-list`);
  const signal = state.off.signal;
  box.addEventListener("keydown", onKey, { signal });
  box.addEventListener("pointerdown", (e) => {  // the list keeps the focus; the field and the buttons take theirs
    if (!e.target.closest("input,button")) { e.preventDefault(); focusTarget(state).focus({ preventScroll: true }); }
  }, { signal });
  document.addEventListener("pointerdown", (e) => {
    if (box.contains(e.target) || button.contains(e.target)) return;
    closePop(false);
    if (sheet) {  // the click that follows must not reach what is under the scrim
      const swallow = (click) => { click.preventDefault(); click.stopPropagation(); };
      document.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => document.removeEventListener("click", swallow, { capture: true }), 600);
    }
  }, { signal, capture: true });
  addEventListener("resize", () => closePop(false), { signal });
  if (kind === "model") load();  // quietly, also when there is a catalog: proofs may have changed
  render();
  place();
  focusTarget(state).focus({ preventScroll: true });
}

const focusTarget = (state) => (state.search && !state.field.hidden ? state.search : state.list);

function closePop(refocus) {
  const state = open;
  if (!state) return;
  open = null;
  state.off.abort();
  state.box.remove();
  state.button.setAttribute("aria-expanded", "false");
  state.button.removeAttribute("aria-controls");
  if (refocus) state.button.focus({ preventScroll: true });
}

// Above the chip, left edges aligned, kept in the window (the composer sits low); a sheet needs no place.
function place() {
  if (!open || open.sheet) return;
  const { box, button } = open;
  const rect = button.getBoundingClientRect();
  const width = box.offsetWidth, height = box.offsetHeight;
  const above = rect.top - 14, below = innerHeight - rect.bottom - 14;
  const top = above >= Math.min(height, 160) || above >= below;
  box.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - width - 8))}px`;
  box.style.maxHeight = `${Math.max(160, Math.min(440, top ? above : below))}px`;
  if (top) {
    box.style.top = "auto";
    box.style.bottom = `${Math.max(8, innerHeight - rect.top + 6)}px`;
  } else {
    box.style.bottom = "auto";
    box.style.top = `${Math.max(8, rect.bottom + 6)}px`;
  }
}

// Letters typed within 700 ms make a prefix that picks the next row whose name starts with it.
let typed = "", typedTimer = null;
function typeahead(key, labels, from) {
  clearTimeout(typedTimer);
  typedTimer = setTimeout(() => { typed = ""; }, 700);
  typed += key.toLocaleLowerCase();
  const same = [...typed].every((c) => c === typed[0]);
  const prefix = same ? typed[0] : typed;
  const start = prefix.length === 1 ? from + 1 : from;
  for (let i = 0; i < labels.length; i += 1) {
    const at = (start + i + labels.length) % labels.length;
    if (labels[at].toLocaleLowerCase().startsWith(prefix)) return at;
  }
  return -1;
}

// The row the keyboard is on: marked, named by the list (or the field) through aria-activedescendant.
function setActive(n, scroll = true) {
  const { options, list, search, field } = open;
  open.active = options.length ? Math.max(0, Math.min(n, options.length - 1)) : -1;
  options.forEach((el, i) => el.classList.toggle("active", i === open.active));
  const holder = search && !field.hidden ? search : list;
  if (open.active >= 0) {
    holder.setAttribute("aria-activedescendant", options[open.active].id);
    if (scroll) options[open.active].scrollIntoView({ block: "nearest" });
  } else {
    holder.removeAttribute("aria-activedescendant");
  }
}

function onKey(e) {
  if (!open || e.isComposing || e.keyCode === 229) return;
  const { search, options } = open;
  if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    closePop(true);
    return;
  }
  if (e.key === "Tab") {  // closes, and the chip takes the focus: the Tab that follows moves on from it
    closePop(true);
    return;
  }
  const inSearch = document.activeElement === search;
  const move = (n) => { e.preventDefault(); setActive(n); };
  if (e.key === "ArrowDown") move(open.active + 1);
  else if (e.key === "ArrowUp") move(open.active - 1);
  else if (e.key === "Home" && !inSearch) move(0);
  else if (e.key === "End" && !inSearch) move(options.length - 1);
  else if (e.key === "Enter" || (e.key === " " && !inSearch)) {
    e.preventDefault();
    options[open.active]?.click();
  } else if (!inSearch && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
    const n = typeahead(e.key, options.map((el) => el.getAttribute("data-label") || ""), open.active);
    if (n >= 0) setActive(n);
  }
}

// `menu`: a row of the level menu (menuitemradio), else an option of the model list.
function option({ key, selected, title, main, tags, sub, aside, onpick, pick, menu = false, disabled = false }) {
  const kind = menu ? { role: "menuitemradio", "aria-checked": String(selected) }
    : { role: "option", "aria-selected": String(selected) };
  const el = h("div", { class: "pop-opt mp-opt", id: `${open.id}-o${open.options.length + 1}`, ...kind, "data-key": key,
    "data-pick": pick ?? "", "data-label": main, title: title || null, onclick: onpick, "aria-disabled": disabled ? "true" : null,
    onpointermove: () => { const n = open?.options.indexOf(el); if (n >= 0 && n !== open.active) setActive(n, false); } },
  h("span", { class: "pop-tick", "aria-hidden": "true" }, selected && icon("tick")),
  h("span", { class: "pop-main" },
    h("span", { class: "pop-line" }, h("span", { class: "pop-label mp-id" }, main), tags),
    sub && h("span", { class: "pop-sub mp-sub" }, sub)),
  aside && h("span", { class: "pop-aside" }, aside));
  open.options.push(el);
  return el;
}

function render() {
  if (!open) return;
  fill(open.status);  // the parts below say what is wrong with the list; a refused choice comes last
  const was = open.options[open.active]?.getAttribute("data-key");
  open.options = [];
  if (open.kind === "model") renderModels();
  else renderEffort();
  if (open.problem) open.status.append(h("p", { class: "mp-error" }, open.problem));
  // The rows are known now: the keyboard stays on its row, else on the marked one, else on the first.
  const query = open.search && !open.field.hidden && open.search.value.trim();
  const same = was ? open.options.findIndex((el) => el.getAttribute("data-key") === was) : -1;
  const current = open.options.findIndex((el) => el.getAttribute("aria-selected") === "true" || el.getAttribute("aria-checked") === "true");
  setActive(query ? 0 : same >= 0 ? same : current >= 0 ? current : 0);
  place();
}

// The state of the list: three skeleton rows while it loads, the reason when it failed or cannot be offered.
function waiting() {
  return h("div", { class: "pop-skel", "aria-busy": "true" }, h("span", { class: "sr" }, "모델 목록을 불러오는 중"),
    h("div", { class: "skel w80" }), h("div", { class: "skel w60" }), h("div", { class: "skel w80" }));
}

function renderModels() {
  if (multi()) { renderGrouped(); return; }
  const { list, foot, search, field } = open;
  const models = catalog?.models ?? [];
  field.hidden = open.holder.hidden = models.length <= SEARCH_FROM;
  const query = field.hidden ? "" : search.value.trim().toLowerCase();
  const { model } = hooks.choice();
  const rows = [];
  if (catalog && !catalog.supported) {
    fill(open.status, h("p", { class: "mp-reason" }, catalog.reason || "이 연결에서는 모델을 고를 수 없습니다."));
    fill(list);
  } else if (!catalog) {
    if (loadError) {
      open.status.classList.add("error");
      fill(open.status, h("p", null, "모델 목록을 가져오지 못했습니다"), h("p", { class: "help" }, loadError.message),
        h("div", { class: "row" }, btn("다시 시도", (e) => busy(e.currentTarget, () => load(true)),
          { kind: "small", attrs: { "data-key": "models-retry" } })));
    } else {
      fill(open.status, waiting());
    }
    fill(list);
  } else {
    open.status.classList.remove("error");
    if (!query) {
      const resolved = catalog.default.resolved;
      rows.push(option({ key: "opt-default", selected: !model, pick: "", main: "프로젝트 기본값",
        sub: resolved ? `지금은 ${resolved}` : catalog.app ? "계정의 기본 모델 (모델을 지정하지 않음)" : "기본 모델을 알 수 없습니다",
        tags: resolved && (catalog.default.proven ? h("span", { class: "chip good" }, "확인됨")
          : checking() && h("span", { class: "chip" }, "연결 확인 중…")),
        title: resolved ? `프로젝트 기본값: ${resolved}` : "프로젝트 기본값", onpick: () => pick(null) }));
    }
    const sorted = models.map((m, i) => [m, i]).sort((a, b) => ORDER(a[0]) - ORDER(b[0]) || a[1] - b[1]).map(([m]) => m);
    for (const m of sorted) {
      if (query && !`${m.id} ${m.name}`.toLowerCase().includes(query)) continue;
      // A failed model is shown with its reason; picking it opens the notice that tests it again.
      rows.push(option({ key: `opt-${m.id}`, selected: model === m.id, pick: m.id, main: m.id, title: m.failed ? `${m.id}: ${m.failed}` : m.id,
        sub: m.failed ? `연결 테스트 실패 · ${m.failed}` : m.name && m.name !== m.id ? m.name : null,
        tags: [m.proven ? h("span", { class: "chip good" }, "확인됨")
          : m.failed ? h("span", { class: "chip crit" }, "확인 실패")
          : checking() && h("span", { class: "chip" }, "연결 확인 중…"),
          m.text_mode && h("span", { class: "chip" }, "글로 답하는 방식"),
          windowChip(m.window),  // its context window; where the number came from is in the tooltip
          modelHint(`${catalog.backend}|${m.id}`, koguardCounts(app))],
        aside: m.variants?.length > 0 && [icon("gauge", "s14"), "추론"],
        onpick: () => (m.failed ? retry(m.id) : pick(m.id)) }));
    }
    // A chosen model the list no longer has stays visible and can be left.
    if (model && !modelOf(model) && !query) {
      rows.push(option({ key: `opt-${model}`, selected: true, pick: model, main: model, title: model,
        sub: "목록에 없는 모델", onpick: () => pick(model) }));
    }
    if (loadError) fill(open.status, h("p", { class: "mp-error" }, loadError.message));
    // Models are listed, only something about them is missing (the levels): a note, not an error.
    else if (catalog.error) fill(open.status, h("p", { class: models.length ? "mp-hint" : "mp-error" }, catalog.error));
    fill(list, rows.length ? rows : h("p", { class: "pop-status" }, query ? "찾는 모델이 없습니다." : "모델이 없습니다."));
  }
  modelFoot();
}

function modelFoot() {
  const { foot } = open;
  if (!foot.childElementCount) {
    const again = btn("목록 새로 고침", (e) => busy(e.currentTarget, () => load(true)),
      { kind: "quiet small", glyph: "sync", attrs: { "data-key": "models-refresh" } });
    foot.append(h("p", { class: "mp-note" }, "이 대화에만 적용됩니다. 기본값은 설정 › AI 연결에서 바꿉니다."),
      h("p", { class: "mp-note mp-next", hidden: true }, "다음 질문부터 적용됩니다."), again);
  }
  foot.querySelector(".mp-next").hidden = !hooks.answering?.();
  ownId(foot);
}

// An app connection with a model list also takes a full model ID typed in (its spelling is checked by the server).
function ownId(foot) {
  const here = foot.querySelector(".mp-own");
  if (!(catalog?.app && catalog.supported)) { here?.remove(); return; }
  if (here) return;
  const input = h("input", { type: "text", class: "input", id: `${open.id}-own`, maxlength: "80", autocomplete: "off", spellcheck: "false",
    placeholder: "claude-…", "aria-label": "모델 ID 직접 입력", "data-key": "model-own" });
  const use = () => {
    const id = input.value.trim();
    if (id) pick(id);
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); use(); }
    else if (e.key !== "Escape" && e.key !== "Tab") e.stopPropagation();  // letters typed here are not the list's type-ahead
  });
  foot.prepend(h("div", { class: "mp-own row" }, input,
    btn("이 ID 쓰기", use, { kind: "small", attrs: { "data-key": "model-own-use" } })));
}

// Several connections on: one listbox, a group per connection (heading = its name and its level in words).
// A connection that cannot be used shows one row with the reason: focusable, not selectable.
function renderGrouped() {
  const { list } = open;
  open.holder.hidden = open.field.hidden = true;
  open.status.classList.remove("error");
  const { model } = hooks.choice();
  const now = currentId();
  const groups = connections.enabled().map((card) => {
    const id = card.connection;
    const gid = `${open.id}-g-${id}`;
    const name = card.name || card.label;
    const rows = [];
    const here = id === now;
    const pickHere = (next) => () => pickIn(id, next);
    if (card.level !== "ok") {
      const why = [card.reason, card.fix].filter(Boolean).join(" ") || card.level_chip;
      rows.push(option({ key: `opt-${id}-off`, selected: false, pick: "", main: `${name} · 지금 쓸 수 없음`, sub: why, title: why, disabled: true,
        onpick: () => { open.problem = why; render(); } }));
    } else {
      const found = connections.catalogOf(id);
      const cat = found?.cat;
      if (!found) connections.loadCatalog(id, false, app);
      if (!cat) {
        rows.push(found?.error ? h("p", { class: "mp-conn-note" }, `모델 목록을 가져오지 못했습니다: ${found.error.message}`)
          : h("p", { class: "mp-conn-note" }, "모델 목록을 불러오는 중"));
        if (found?.error) rows.push(option({ key: `opt-${id}-default`, selected: here && !model, pick: "", main: "기본 모델", onpick: pickHere(null) }));
      } else if ((card.app && !(cat.app && cat.supported)) || card.kind === "claude_api" || cat.supported === false) {
        rows.push(option({ key: `opt-${id}-default`, selected: here, pick: "", main: "앱 설정에 따름",
          sub: cat.reason || "이 연결은 모델을 자체 설정으로 정합니다", onpick: pickHere(null) }));
      } else {
        const resolved = cat.default?.resolved;
        rows.push(option({ key: `opt-${id}-default`, selected: here && !model, pick: "", main: "기본 모델",
          sub: resolved ? `지금은 ${resolved}` : null, onpick: pickHere(null) }));
        const sorted = (cat.models || []).map((m, i) => [m, i]).sort((a, b) => ORDER(a[0]) - ORDER(b[0]) || a[1] - b[1]).map(([m]) => m);
        for (const m of sorted) {
          const why = m.failed ? `연결 테스트 실패 · ${m.failed}` : null;
          rows.push(option({ key: `opt-${id}-${m.id}`, selected: here && model === m.id, pick: m.id, main: m.id, title: why || m.id, disabled: !!m.failed,
            sub: why || (m.name && m.name !== m.id ? m.name : null),
            tags: m.proven ? h("span", { class: "chip good" }, "확인됨") : m.failed ? h("span", { class: "chip crit" }, "확인 실패") : null,
            aside: m.variants?.length > 0 && [icon("gauge", "s14"), "추론"],
            onpick: m.failed ? () => { open.problem = why; render(); } : pickHere(m.id) }));
        }
      }
    }
    return h("div", { class: "mp-group", role: "group", "aria-labelledby": gid },
      h("div", { class: "mp-ghead", id: gid }, name, connections.levelChip(card)), rows);
  });
  fill(list, groups.length ? groups : h("p", { class: "pop-status" }, "켜 둔 연결이 없습니다."));
  modelFoot();
}

async function pickIn(id, model) {
  if (trial && !trial.running && !trial.chosen) trial = null;
  if (currentId() === id && (hooks.choice().model ?? null) === model) {
    closePop(true);
    return;
  }
  const change = { connection: id, model, effort: null };
  await choose(change);
}

function renderEffort() {
  const { list, foot } = open;
  const effort = visibleEffort();
  const level = levels();
  if (level.pending) {
    fill(open.status, waiting());
    fill(list);
    if (!loading) load();
    fill(foot);
    return;
  }
  const rows = [];
  if (level.reason) fill(open.status, h("p", { class: "mp-reason" }, level.reason));
  // Leaving a level already chosen is always possible.
  if (!level.reason || effort) {
    rows.push(option({ key: "eff-auto", menu: true, selected: !effort, pick: "", main: appLevels() ? "설정 따르기" : "자동",
      sub: appLevels() ? effortLabel(catalog.default_effort || "자동") : "질문에 맞게 정합니다",
      title: "추론 강도 기본값 사용", onpick: () => pickEffort(null) }));
  }
  const all = [...(level.variants || [])];
  if (effort && !all.includes(effort) && level.variants && !appLevels()) all.push(effort);
  for (const id of all) {
    const label = effortLabel(id);
    rows.push(option({ key: `eff-${id}`, menu: true, selected: effort === id, pick: id, main: label, title: id,
      sub: WHY[id] || (label !== id ? id : null), onpick: () => pickEffort(id) }));
  }
  if (effort && level.reason) rows.push(option({ key: `eff-${effort}`, menu: true, selected: true, pick: effort,
    main: effortLabel(effort), title: effort, sub: effortLabel(effort) !== effort ? effort : null, onpick: () => closePop(true) }));
  fill(list, rows);
  fill(foot, level.variants && h("p", { class: "mp-note" }, appLevels()
    ? "모델과 조직 정책에 따라 실제 적용 단계가 낮아질 수 있습니다." : catalog?.backend === "opencode" ? "단계는 OpenCode 설정이 알려 준 것입니다" : "연결에서 지원하는 단계입니다."),
    level.variants && hooks.answering?.() && h("p", { class: "mp-note" }, "다음 질문부터 적용됩니다."));
}

// A model that failed is not chosen: its test runs again, and it can be chosen once it passes.
function retry(id) {
  closePop(true);
  startTrial(id);
}

async function pick(id) {
  if (trial && !trial.running && !trial.chosen) trial = null;  // another choice leaves the notice of a retest
  if ((hooks.choice().model ?? null) === id) {
    closePop(true);
    return;
  }
  await choose({ model: id });
}

async function pickEffort(id) {
  if ((hooks.choice().effort ?? null) === id) {
    closePop(true);
    return;
  }
  await choose({ effort: id });
}

async function choose(change) {
  const state = open;
  try {
    await hooks.choose(change);
  } catch (error) {
    if (open === state) {
      state.problem = error.message;
      render();
    }
    return;
  }
  if (open === state) closePop(true);
  hooks.repaint();
}

// --- a model that never passed the connection test --------------------------------------------------

function paintNotice() {
  const model = trial && !trial.chosen ? trial.model : hooks.choice().model;
  const found = model && catalog?.supported ? modelOf(model) : null;
  // Only a model that failed its check (or one being checked again from here) has a notice: no gate otherwise.
  const retesting = trial?.model === model && (trial.running || trial.error || !trial.chosen);
  if (!found || !(found.failed || retesting)) {
    if (notice.firstChild) notice.replaceChildren();
    return;
  }
  const mine = trial?.model === model ? trial : null;
  const steps = mine?.steps || [];
  const current = steps.find((s) => s.state === "run");
  const key = JSON.stringify([model, mine?.running, mine?.error, current?.label, found.proven, found.failed]);
  if (notice.dataset.key === key) return;
  notice.dataset.key = key;
  if (mine?.running) {
    fill(notice, callout("info", [h("p", null, `${model} 연결 테스트 중입니다${current ? ` · ${current.label} 확인 중` : ""}`),
      h("p", { class: "small muted" }, "모델에 짧은 요청을 한 번 보냅니다. 잠시 기다려 주세요.")],
    { glyph: null, action: h("span", { class: "spin", "aria-hidden": "true" }) }));
    return;
  }
  if (found.proven) {  // a failed model tested again from the list, now passing: one click chooses it
    fill(notice, callout("good", h("p", null, `${model} 연결 테스트를 통과했습니다.`), { head: model,
      action: btn("이 모델 쓰기", (e) => busy(e.currentTarget, async () => {
        try {
          await hooks.choose({ model });
          trial = null;
        } catch (error) {
          toast(error.message);
        }
        paint();
        hooks.repaint();
      }), { kind: "small", attrs: { "data-key": "model-use" } }) }));
    return;
  }
  fill(notice, callout("warn", [h("p", null, found.failed && !mine ? `연결 테스트를 통과하지 못했습니다 · ${found.failed}` : NOT_TESTED),
    mine?.error && h("p", { class: "message small" }, mine.error),
    h("p", { class: "small muted" }, "다시 확인해 통과하면 이 모델로 질문할 수 있습니다.")],
  { head: model, action: btn("이 모델로 연결 테스트", () => startTrial(model),
    { kind: "small", attrs: { "data-key": "model-test" } }) }));
}

async function startTrial(model) {
  trial = { model, running: true, steps: [], error: null, chosen: hooks.choice().model === model };
  paintNotice();
  try {
    await app.api("/api/settings/test", "POST", { model });
  } catch (error) {
    trial = { ...trial, running: false, error: error.message };
    paintNotice();
    return;
  }
  poll();
}

async function poll() {
  clearTimeout(polling);
  const mine = trial;
  let data;
  try {
    data = await app.api("/api/settings/test");
  } catch (error) {
    if (trial === mine) trial = { ...mine, running: false, error: error.message };
    paintNotice();
    return;
  }
  if (trial !== mine) return;
  if (data.running) {
    trial = { ...mine, steps: data.steps || [] };
    paintNotice();
    polling = setTimeout(poll, 1000);
    return;
  }
  const failed = (data.result?.steps || data.steps || []).find((s) => s.state === "fail");
  const ok = !data.error && data.result?.ok === true;
  const reason = data.error || data.result?.error || (failed && `${failed.label}${failed.detail ? `: ${failed.detail}` : ""}`)
    || "연결 테스트를 통과하지 못했습니다.";
  trial = { ...mine, running: false, steps: data.steps || [], error: ok ? null : reason };
  try {
    await load();
    await app.loadStatus();
  } catch { /* the notice keeps what it knows */ }
  if (ok && data.saved) savedToast(app, data.saved);
  else if (ok) toast(`${mine.model} 연결을 확인했습니다`);
  paint();
  hooks.repaint();
}

init();
const self = { bar, row, paint, reset, warm, stale, isOpen, hasLevels, unavailable, closePop };
made.push(self);
return self;
}
