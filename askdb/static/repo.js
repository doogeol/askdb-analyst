// 저장소 분석: the section of a GitHub source on 자료 that turns on the whole history, shows how the fetch
// stands, the settings and the branches, and the dialog that tells what a full import costs (design repo-analytics §6).
import { h, icon, fill, btn, busy, callout, confirmDialog, errorCallout, iconButton, num, openDialog, toast, when,
  copyText } from "./ui.js";

const OFF_LINE = "최근 2,000개 커밋, 기본 브랜치만 분석합니다";
const READ_ONLY = "원격 저장소는 읽기만 합니다. 아무것도 올리거나 바꾸지 않습니다.";
const MAIL_WARNING = "이메일 주소가 웨어하우스와 AI 모델로 전송되는 답에 포함될 수 있습니다";
const SLOW = 3000, IDLE = 30000;  // ms between two reads while a job runs or is waiting, and otherwise
const DATE = /^\d{4}-\d{2}-\d{2}$/;
// state -> [word, tone, glyph]
const STATES = {
  running: ["받는 중", "info", null], pending: ["반영 대기", "warn", "queue"], ready: ["준비됨", "good", "tick"],
  stopped: ["멈춤", "warn", "stop"], partial: ["일부만 받음", "warn", "warn"], auth: ["인증 필요", "warn", "lock"],
  failed: ["실패", "crit", "warn"], limit: ["한도 초과", "crit", "warn"], never: ["받기 전", "", "clock"],
};
const EVERY = [["5", "5분"], ["10", "10분"], ["30", "30분"], ["60", "60분"], ["off", "끔"]];

let app = null;
const controllers = new Map();  // `${project}|${source}` -> the section; it outlives the card that shows it
let seq = 0;

export function init(given) { app = given; }

// Stops every read and forgets the sections (a project was left or reloaded).
export function reset() {
  for (const c of controllers.values()) clearTimeout(c.timer);
  controllers.clear();
}

// One decimal and a space: "1.4 GB".
function size(n) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "";
  if (n < 1000) return `${num(n)} B`;
  const [value, unit] = n < 1e6 ? [n / 1e3, "KB"] : n < 1e9 ? [n / 1e6, "MB"] : n < 1e12 ? [n / 1e9, "GB"] : [n / 1e12, "TB"];
  return `${num(Math.round(value * 10) / 10)} ${unit}`;
}

const clockOf = (iso) => when(iso).replace(/^오늘 /, "");

function minutesUntil(iso) {
  const minutes = Math.round((Date.parse(iso) - Date.now()) / 60000);
  if (!Number.isFinite(minutes) || minutes < 1) return "곧";
  return minutes >= 90 ? `${Math.round(minutes / 60)}시간 뒤` : `${minutes}분 뒤`;
}

const recent = (iso, seconds) => !!iso && Math.abs(Date.now() - Date.parse(iso)) < seconds * 1000;

// --- the section of one source -------------------------------------------------------------------

function controllerOf(name) {
  const key = `${app.base()}|${name}`;
  let c = controllers.get(key);
  if (!c) {
    c = { name, url: `${app.base()}/sources/${encodeURIComponent(name)}/repo`, data: null, error: null, all: false,
      loading: false, timer: null, formOpen: false, form: null };
    c.head = h("div", { class: "repo-head" });
    c.formBox = h("div", { class: "repo-formbox", hidden: true });
    c.body = h("div", { class: "repo-body" });
    c.node = h("section", { class: "repo", "aria-label": "저장소 분석" }, c.head, c.formBox, c.body);
    controllers.set(key, c);
  }
  return c;
}

// Shows the section of `source` (a GitHub source) in `container`. The card is built again whenever the list repaints:
// the section is kept and moved, so that a form being filled in and the timers stay as they are.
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
    c.data = await app.api(`${c.url}${c.all ? "?all=1" : ""}`);
    c.error = null;
  } catch (error) {
    c.error = error;
  } finally {
    c.loading = false;
  }
  paint(c);
  schedule(c);
}

// On screen: in the page, and not inside a view that is hidden.
const shown = (c) => c.node.isConnected && c.node.getClientRects().length > 0;

// A read every 3 s while a job runs or waits, else every 30 s; none once the card is gone, and none in a hidden window.
function schedule(c) {
  clearTimeout(c.timer);
  c.timer = null;
  if (!shown(c)) return;
  const quick = c.data && (c.data.running || c.data.state === "running" || c.data.state === "pending");
  c.timer = setTimeout(() => {
    c.timer = null;
    if (!shown(c)) return;
    if (document.visibilityState !== "visible") schedule(c);
    else load(c);
  }, quick ? SLOW : IDLE);
}

async function act(c, work) {
  try {
    await work();
  } catch (error) {
    app.fail(error);
  }
  await load(c);
  app.loadStatus().then(() => app.paintShell(), () => {});
}

const post = (c, path, body) => app.api(`${c.url}/${path}`, "POST", body || {});

function paint(c) {
  const { data } = c;
  if (!data) {
    fill(c.head, h("h3", { class: "repo-title" }, "저장소 분석"));
    fill(c.body, c.error
      ? callout("crit", h("p", { class: "message" }, c.error.message), { head: "저장소 분석 상태를 불러오지 못했습니다.",
        action: btn("다시 시도", () => load(c), { kind: "small", attrs: { "data-key": `repo-retry-${c.name}` } }) })
      : h("p", { class: "small muted", role: "status" }, "불러오는 중…"));
    return;
  }
  const on = data.enabled;
  fill(c.head, h("h3", { class: "repo-title" }, "저장소 분석"),
    on && h("div", { class: "repo-head-acts" },
      btn("설정", () => toggleForm(c), { kind: "quiet small", glyph: "gear", attrs: { "data-key": `repo-settings-${c.name}`,
        "aria-expanded": String(c.formOpen), "aria-controls": `repo-form-${c.name}` } })));
  if (!on) {
    c.formOpen = false;
    c.form = null;
    c.formBox.hidden = true;
    fill(c.formBox);
    fill(c.body, h("div", { class: "repo-off" },
      h("p", { class: "small muted" }, OFF_LINE),
      btn("전체 이력 분석 켜기", () => costDialog(c.name), { kind: "small", attrs: { "data-key": `repo-on-${c.name}` } })));
    return;
  }
  c.formBox.hidden = !c.formOpen;
  fill(c.body, statusBlock(c), branchBlock(c), h("div", { class: "repo-foot" },
    btn("캐시 지우고 다시 받기", () => resetDialog(c), { kind: "quiet small", glyph: "trash",
      attrs: { "data-key": `repo-reset-${c.name}` } })));
}

// --- status --------------------------------------------------------------------------------------

function statusBlock(c) {
  const { data } = c;
  const st = data.status || {}, watch = data.watch || {}, state = data.state;
  const [word, tone, glyph] = STATES[state] || STATES.never;
  const chip = h("span", { class: `chip ${tone}`.trim() },
    state === "running" ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(glyph), word);
  const key = (what) => `repo-${what}-${c.name}`;
  const button = (label, work, extra = {}) => btn(label, (e) => busy(e.currentTarget, () => act(c, work)),
    { kind: extra.primary ? "primary small" : "small", attrs: { "data-key": key(extra.key) } });
  const check = (label) => button(label, async () => {
    const { result, started } = await post(c, "check");
    const told = { same: "새 커밋이 없습니다.",
      changed: started ? "새 커밋을 받기 시작합니다." : "새 커밋이 있습니다. 다른 저장소를 받는 중이라 잠시 뒤 받습니다.",
      auth: "인증이 필요합니다.", failed: "확인하지 못했습니다.", running: "이미 받는 중입니다." }[result];
    if (told) toast(told);
  }, { key: "check" });
  const start = (label) => button(label, () => post(c, "start"), { primary: true, key: "start" });
  let text = "", bar = null, actions = [];
  switch (state) {
    case "running": {
      const phase = st.phase, percent = typeof st.percent === "number" ? Math.max(0, Math.min(100, st.percent)) : null;
      bar = h("progress", { max: "100", "aria-label": "저장소 받기 진행" });  // without a value it moves back and forth
      if (phase === "extract") {
        text = `커밋 정리 중 ${num(st.done || 0)} / ${num(st.total || 0)}`;
        if (st.total) bar.value = Math.min(100, (st.done || 0) / st.total * 100);
      } else if (phase === "clone" || phase === "fetch") {
        text = phase === "fetch" && st.new_commits > 0 ? `새 커밋 ${num(st.new_commits)}개 받는 중…`
          : `이력 받는 중${percent === null ? "" : ` ${Math.round(percent)}%`}${st.cache_bytes ? ` · ${size(st.cache_bytes)}` : ""}`;
        if (percent !== null) bar.value = percent;
      } else {
        text = phase === "check" ? "새 커밋 확인 중…" : "마무리하는 중…";
      }
      actions = [button("중지", () => post(c, "stop"), { key: "stop" })];
      break;
    }
    case "pending":
      text = `${st.new_commits > 0 ? `새 커밋 ${num(st.new_commits)}개 ` : "새 커밋 "}반영 대기 ${app.state.project?.warehouse?.exists ? "(질문이 끝나면 반영합니다)" : "(동기화하면 반영됩니다)"}`;
      actions = [check("지금 확인")];
      break;
    case "ready": {
      const reflected = st.new_commits > 0 && st.finished_at && (!st.checked_at || st.finished_at >= st.checked_at);
      const checked = [st.checked_at, watch.checked_at].filter(Boolean).sort().pop();  // the later of the two
      text = reflected ? `${clockOf(st.finished_at)} 새 커밋 ${num(st.new_commits)}개 반영`
        : recent(checked, 120) ? "방금 확인 · 새 커밋 없음"
          : checked ? `${when(checked)} 확인 · 새 커밋 없음`
            : data.published?.published_at ? `${when(data.published.published_at)} 반영` : "준비됐습니다";
      actions = [check("지금 확인")];
      break;
    }
    case "stopped":
    case "partial":
      text = st.message || (state === "stopped" ? "중지했습니다. 받은 것은 그대로 남아 있습니다." : "일부만 받았습니다.");
      actions = [start("이어서 받기")];
      break;
    case "auth":
      text = "이 컴퓨터의 git 로그인 정보를 확인한 뒤 다시 확인하세요.";
      actions = [check("다시 확인")];
      break;
    case "failed":
      text = st.message || "받지 못했습니다.";
      actions = [check("다시 확인")];
      break;
    case "limit":
      text = st.message || "캐시가 한도를 넘어 멈췄습니다.";
      actions = [start("이어서 받기"), btn("설정", () => { c.formOpen = true; ensureForm(c); paint(c); c.formBox.scrollIntoView?.({ block: "nearest" }); },
        { kind: "small", attrs: { "data-key": key("limit-settings") } })];
      break;
    default:
      text = "아직 받지 않았습니다.";
      actions = [start("받기 시작")];
  }
  const counts = [typeof st.branches === "number" && `브랜치 ${num(st.branches)}${st.branches_cut > 0 ? ` (${num(st.branches_cut)}개 제외)` : ""}`,
    typeof st.commits === "number" && `커밋 ${num(st.commits)}`, typeof st.files === "number" && `변경 파일 ${num(st.files)}`,
    typeof st.cache_bytes === "number" && `캐시 ${size(st.cache_bytes)}`].filter(Boolean).join(" · ");
  return h("div", { class: "repo-status" },
    h("p", { class: "repo-label" }, "동기화 상태"),
    h("div", { class: "repo-line", role: "status" }, chip, h("span", { class: "repo-text num" }, text), h("span", { class: "repo-acts" }, actions)),
    bar,
    watch.fails > 0 && watch.next_at && state !== "auth" && h("p", { class: "small muted warn-text" }, icon("warn"),
      h("span", null, `확인 실패 · ${minutesUntil(watch.next_at)} 다시 확인`)),
    data.day_failing && callout("warn", h("p", null, "하루 동안 확인하지 못했습니다.")),
    data.published?.needs_full && h("p", { class: "small muted" }, "일부(표 파일 등)는 다음 전체 동기화에서 반영됩니다."),
    counts && h("p", { class: "repo-counts num" }, counts));
}

// --- branches ------------------------------------------------------------------------------------

function branchBlock(c) {
  const { data } = c;
  const rows = data.branches || [];
  if (!rows.length) return null;
  const head = ["브랜치", "마지막 커밋", "반영한 위치", "앞/뒤", "상태"];
  const row = (b) => h("tr", null,
    h("td", null, b.branch, b.is_default && " (기본)"),
    h("td", { class: "num" }, b.head_at ? when(b.head_at) : "–"),
    h("td", null, b.head_sha ? h("span", { class: "repo-sha" },
      h("span", { class: "mono", title: b.head_sha }, b.head_sha.slice(0, 7)),
      iconButton("copy", `${b.branch} 커밋 해시 복사`, () => copyText(b.head_sha, null, "해시를 복사했습니다"), { cls: "small" })) : "–"),
    h("td", { class: "num" }, b.is_default ? "–" : `+${num(b.ahead || 0)} / −${num(b.behind || 0)}`),
    h("td", null, b.rewritten > 0 ? h("span", { class: "chip warn" }, `↻ 다시 씀 ${num(b.rewritten)}`)
      : h("span", { class: "chip good" }, "✓ 최신")));
  const left = (data.branch_total || 0) - rows.length;
  return h("div", { class: "repo-branches" },
    h("div", { class: "tablecard card" },
      h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "브랜치 목록" },
        h("table", null, h("caption", { class: "sr" }, `브랜치 ${num(data.branch_total || rows.length)}개`),
          h("thead", null, h("tr", null, head.map((label) => h("th", { scope: "col" }, label)))),
          h("tbody", null, rows.map(row))))),
    left > 0 && (c.all
      ? h("p", { class: "small muted" }, `처음 ${num(rows.length)}개만 보여 줍니다.`)
      : btn(`… ${num(left)}개 더 보기`, (e) => busy(e.currentTarget, async () => { c.all = true; await load(c); }),
        { kind: "quiet small", attrs: { "data-key": `repo-more-${c.name}` } })));
}

// --- reset ---------------------------------------------------------------------------------------

async function resetDialog(c) {
  const bytes = c.data?.status?.cache_bytes;
  const yes = await confirmDialog({ title: "캐시를 지우고 다시 받을까요?", ok: "지우고 다시 받기", danger: true,
    text: `지금 캐시${bytes ? ` ${size(bytes)}` : ""}를 지우고 처음부터 다시 받습니다. 원격 저장소는 바뀌지 않습니다.` });
  if (yes) await act(c, () => post(c, "reset", { confirm: true }));
}

// --- settings form -------------------------------------------------------------------------------

function toggleForm(c) {
  c.formOpen = !c.formOpen;
  if (c.formOpen) ensureForm(c);
  paint(c);
  if (c.formOpen) c.form?.first.focus();
}

function ensureForm(c) {
  if (!c.form) {
    c.form = buildForm(c);
    fill(c.formBox, c.form.node);
  }
}

function radioGroup(legend, name, options, current) {
  const box = h("fieldset", { class: "repo-group" }, h("legend", null, legend));
  const inputs = {};
  const opts = h("div", { class: "repo-opts" });
  for (const [value, label, extra] of options) {
    const input = h("input", { type: "radio", name, value, checked: value === current, "aria-label": label ? null : "날짜 이후" });
    inputs[value] = input;
    opts.append(h("span", { class: "repo-opt" }, h("label", { class: "check" }, input, label && h("span", null, label)), extra));
  }
  box.append(opts);
  return { box, inputs, value: () => Object.keys(inputs).find((k) => inputs[k].checked) };
}

function buildForm(c) {
  const s = { ...c.data.defaults, ...(c.data.settings || {}) };
  const id = `repo-${++seq}`;
  const branchesNow = Array.isArray(s.branches) ? "list" : s.branches;
  const historyNow = s.history && typeof s.history === "object" ? ("last" in s.history ? "last" : "since") : "all";
  const field = (attrs) => h("input", { class: "input", autocomplete: "off", spellcheck: "false", ...attrs });
  const names = field({ type: "text", maxlength: "1000", placeholder: "main, release/1.2", "aria-label": "지정할 브랜치 이름 (쉼표로 구분)",
    value: Array.isArray(s.branches) ? s.branches.join(", ") : "", onfocus: () => { branches.inputs.list.checked = true; } });
  const last = field({ type: "number", min: "1", max: "500000", inputmode: "numeric", "aria-label": "최근 커밋 개수",
    value: String(s.history?.last ?? 5000), onfocus: () => { hist.inputs.last.checked = true; } });
  const since = field({ type: "text", inputmode: "numeric", maxlength: "10", placeholder: "2024-01-01", "aria-label": "이 날짜 이후 (YYYY-MM-DD)",
    value: s.history?.since ?? "", onfocus: () => { hist.inputs.since.checked = true; } });
  const branches = radioGroup("브랜치", `${id}-branches`, [["all", "전체"], ["default", "기본 브랜치만"],
    ["list", "지정", names]], branchesNow);
  const hist = radioGroup("이력", `${id}-history`, [["all", "전체"],
    ["last", "최근", h("span", { class: "repo-inline" }, last, h("span", null, "개"))],
    ["since", "", h("span", { class: "repo-inline" }, since, h("span", null, "이후"))]], historyNow);
  const emails = radioGroup("이메일", `${id}-emails`, [["masked", "가림"], ["domain", "도메인만"], ["plain", "그대로"]], s.emails);
  const consent = h("input", { type: "checkbox", id: `${id}-consent` });
  const warning = h("div", { class: "repo-warning", hidden: s.emails !== "plain" },
    h("p", { class: "small warn-text" }, icon("warn"), h("span", null, MAIL_WARNING)),
    h("label", { class: "check", for: `${id}-consent` }, consent, h("span", null, "이메일 주소를 저장하는 것에 동의합니다")));
  for (const input of Object.values(emails.inputs)) input.addEventListener("change", () => { warning.hidden = emails.value() !== "plain"; });
  const every = h("select", { id: `${id}-watch` }, EVERY.map(([value, label]) => h("option", { value }, label)));
  every.value = s.watch === null || s.watch === undefined ? "off" : String(s.watch);
  const tags = h("input", { type: "checkbox", checked: !!s.tags });
  const cap = field({ type: "number", min: "1", max: "500", step: "any", inputmode: "decimal", id: `${id}-cap`, value: String(s.max_gb) });
  const problem = h("div", { class: "repo-problem" });
  const fail = (message, control) => { fill(problem, callout("crit", h("p", null, message))); control?.focus(); return null; };

  const collect = () => {
    fill(problem);
    const out = { tags: tags.checked, emails: emails.value(), watch: every.value === "off" ? null : Number(every.value) };
    if (branches.value() === "list") {
      const list = names.value.split(",").map((n) => n.trim()).filter(Boolean);
      if (!list.length || list.length > 50) return fail("브랜치 이름을 쉼표로 구분해 1~50개 입력하세요.", names);
      out.branches = list;
    } else out.branches = branches.value();
    if (hist.value() === "last") {
      const n = Number(last.value);
      if (!Number.isInteger(n) || n < 1 || n > 500000) return fail("최근 커밋 수는 1에서 500,000 사이의 정수입니다.", last);
      out.history = { last: n };
    } else if (hist.value() === "since") {
      const day = since.value.trim();
      if (!DATE.test(day) || Number.isNaN(Date.parse(day))) return fail("날짜는 2024-01-01 형식으로 입력하세요.", since);
      out.history = { since: day };
    } else out.history = "all";
    const gb = Number(cap.value);
    if (!Number.isFinite(gb) || gb < 1 || gb > 500) return fail("캐시 한도는 1에서 500 GB 사이입니다.", cap);
    out.max_gb = gb;
    if (out.emails === "plain" && !consent.checked) return fail("이메일 주소를 그대로 저장하려면 동의가 필요합니다.", consent);
    return out;
  };

  const save = (e) => busy(e.currentTarget, async () => {
    const analytics = collect();
    if (!analytics) return;
    try {
      c.data = await put(c, analytics, analytics.emails === "plain");
    } catch (error) {
      if (error !== CANCELLED) fill(problem, errorCallout(error));
      return;
    }
    c.form = null;
    fill(c.formBox);
    c.formOpen = false;
    toast(c.data.started === false ? "설정을 저장했습니다. 다른 저장소를 받는 중이라 끝나면 받기 시작을 누르세요." : "저장했습니다.");
    paint(c);
    schedule(c);
    app.loadStatus().then(() => app.paintShell(), () => {});
  });

  const node = h("div", { class: "repo-form card", id: `repo-form-${c.name}` },
    h("div", { class: "repo-grid" }, branches.box, hist.box, emails.box),
    warning,
    h("div", { class: "repo-grid" },
      h("div", { class: "field" }, h("label", { for: `${id}-watch` }, "새 커밋 확인"), every),
      h("div", { class: "field" }, h("label", { for: `${id}-cap` }, "한도 (GB)"), cap),
      h("label", { class: "check repo-tags" }, tags, h("span", null, "태그 포함"))),
    problem,
    h("div", { class: "repo-acts" },
      btn("저장", save, { kind: "primary small", attrs: { "data-key": `repo-save-${c.name}` } }),
      btn("닫기", () => { c.formOpen = false; paint(c); c.head.querySelector("button")?.focus(); },
        { kind: "small", attrs: { "data-key": `repo-close-${c.name}` } })));
  return { node, first: branches.inputs[branchesNow] };
}

const CANCELLED = Symbol("cancelled");

// PUT of the settings; a change that needs a new cache asks first, naming how big the cache is.
async function put(c, analytics, consent) {
  const body = { analytics };
  if (consent) body.email_consent = true;
  try {
    return await app.api(c.url, "PUT", body);
  } catch (error) {
    if (error.code !== "needs_reset") throw error;
  }
  const bytes = c.data?.status?.cache_bytes;
  const yes = await confirmDialog({ title: "설정을 바꾸면 처음부터 다시 받습니다", ok: "지우고 다시 받기", danger: true,
    text: `캐시를 지우고 다시 받습니다 (지금 캐시 ${bytes ? size(bytes) : "없음"})` });
  if (!yes) throw CANCELLED;
  return app.api(c.url, "PUT", { ...body, confirm: true });
}

// --- the cost dialog (design §6.3) ---------------------------------------------------------------

// Before the first full import: what it takes, and only then the button.
function costDialog(name) {
  const c = controllerOf(name);
  const id = `repo-cost-${++seq}`;
  const first = c.data?.defaults?.max_gb ?? c.data?.settings?.max_gb ?? 20;
  let estimate = null, gone = false;
  const facts = h("p", { id: `${id}-facts`, class: "num", role: "status" }, "확인하는 중…");
  const again = h("div", { class: "repo-estimate-error", hidden: true });
  const cap = h("input", { type: "number", class: "input", min: "1", max: "500", step: "any", inputmode: "decimal", id: `${id}-cap`,
    value: String(first), "aria-label": "캐시 한도 (GB)" });
  const capText = h("span", null);
  const capField = h("div", { class: "field repo-cap", hidden: true }, h("label", { for: `${id}-cap` }, "캐시 한도 (GB)"), cap);
  const limit = () => (Number(cap.value) >= 1 && Number(cap.value) <= 500 ? Number(cap.value) : first);
  const paintLimit = () => { capText.textContent = `캐시가 ${num(limit())} GB를 넘으면 자동으로 멈춥니다.`; };
  paintLimit();
  cap.addEventListener("input", paintLimit);
  const change = btn("한도 바꾸기", () => { capField.hidden = !capField.hidden; if (!capField.hidden) cap.focus(); },
    { kind: "quiet small", attrs: { "data-key": "repo-cap-change" } });
  const yes = h("button", { type: "submit", class: "btn primary", disabled: true }, "받기 시작");

  const ask = async () => {
    estimate = null;
    yes.disabled = true;
    again.hidden = true;
    fill(facts, "확인하는 중…");
    try {
      const found = await post(c, "estimate");
      if (gone) return;
      estimate = found;
      const parts = [`브랜치 ${num(found.branches)}개`, `지금 캐시 ${size(found.cache_bytes)}`, `남은 디스크 ${size(found.free_bytes)}`];
      if (found.server_bytes !== null && found.server_bytes !== undefined) parts.push(`(서버가 알려 준 크기 약 ${size(found.server_bytes)})`);
      fill(facts, parts.join(" · "));
      if (typeof found.max_gb === "number" && cap.value === String(first)) { cap.value = String(found.max_gb); paintLimit(); }
      yes.disabled = false;
    } catch (error) {
      if (gone) return;
      fill(facts, "");
      again.hidden = false;
      fill(again, callout("crit", h("p", { class: "message" }, error.message), { action:
        btn("다시 시도", () => ask(), { kind: "small", attrs: { "data-key": "repo-estimate-retry" } }) }));
    }
  };

  const dialog = openDialog({
    title: `${name} 저장소의 전체 이력을 받습니다`,
    body: h("div", { class: "stack repo-cost" }, facts, again,
      h("p", null, "전체 크기는 받아 봐야 알 수 있습니다. 보통 수 분, 큰 저장소는 한 시간 이상 걸립니다."),
      h("p", null, "받는 동안에도 질문할 수 있고, 언제든 중지했다가 이어서 받을 수 있습니다."),
      h("p", { class: "repo-capline" }, capText, change), capField,
      h("p", { class: "small muted" }, READ_ONLY)),
    footer: [btn("취소", () => dialog.close()), yes],
    onClose: () => { gone = true; },
    onSubmit: () => busy(yes, async () => {
      if (!estimate) return;
      dialog.setError(null);
      const gb = Number(cap.value);
      if (!Number.isFinite(gb) || gb < 1 || gb > 500) {
        capField.hidden = false;
        cap.focus();
        dialog.setError(new Error("캐시 한도는 1에서 500 GB 사이입니다."));
        return;
      }
      try {
        const base = { ...(c.data?.defaults || {}), ...(c.data?.settings || {}) };
        const analytics = { branches: "all", history: "all", emails: base.emails || "masked", tags: !!base.tags,
          watch: base.watch === undefined ? 10 : base.watch, max_gb: gb };
        c.data = await put(c, analytics, analytics.emails === "plain");
        if (!c.data.started) {
          try {
            await post(c, "start");
          } catch (error) {
            if (error?.status !== 409 || error.code !== "busy") throw error;
            dialog.close();  // saved; another repository is being fetched
            toast("저장했습니다. 다른 저장소를 받는 중이라 끝나면 받기 시작을 누르세요.");
            await load(c);
            app.loadStatus().then(() => app.paintShell(), () => {});
            return;
          }
        }
      } catch (error) {
        if (error !== CANCELLED) dialog.setError(error);
        return;
      }
      dialog.close();
      toast("전체 이력을 받기 시작했습니다.");
      await load(c);
      app.loadStatus().then(() => app.paintShell(), () => {});
    }),
  });
  ask();
  return dialog;
}
