// 예약 작업 (design-agent §2.1, §4; docs/agent-contract.md "Phase 1"): the list, the 새 예약 작업 dialog and a job's
// page (실행 기록, 제안, 설정). Everything the server says is put on the page as text.
import { h, icon, fill, btn, busy, callout, confirmDialog, emptyState, errorCallout, num, openDialog, skeleton,
  switchControl, toast } from "./ui.js";
import { view as diffView } from "./diff.js";

const POLL_MS = 5000;  // only while a job runs and the view is on screen
const WATCH_MS = 15000;  // after 지금 실행: look on, the server may not say "running" at once
const PAGES_SHOWN = 8;
const EVERY = [["off", "직접 실행할 때만"], ["1h", "1시간마다"], ["2h", "2시간마다"], ["3h", "3시간마다"], ["4h", "4시간마다"],
  ["6h", "6시간마다"], ["8h", "8시간마다"], ["12h", "12시간마다"], ["24h", "매일 (시각 지정)"], ["weekdays", "평일만 매일 (시각 지정)"],
  ["weekly", "매주 (요일과 시각)"], ["custom", "직접 입력 (시간 단위)"]];
const FIXED = new Set(["24h", "weekdays", "weekly"]);  // run at a time of day; the others count from the last run
const DAYS = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"];  // 0 is Monday, as the server counts
const MAX_HOURS = 168;
const MODES = [["suggest", "제안만"], ["auto", "자동 적용(되돌릴 수 있음)"]];
const TONES = { blocked: "crit", running: "info", proposals: "warn", paused: "warn", failed: "crit" };
const RESULT_TONES = { blocked: "crit", missed: "warn", ok: "good", nothing: "", partial: "warn", failed: "crit", stopped: "", limit: "warn", interrupted: "warn" };
const TRIGGERS = { schedule: "예약", catch_up: "놓친 실행", manual: "직접" };
const SUBS_NOTE = "구독 내용을 AI로 보내려면 구독에서 따로 동의해야 합니다";
const STARTS = {
  encyclopedia: ["고른 자료를 바탕으로 주제별 백과사전 문서를 만들어 줘. 문서마다 개요와 주요 사실을 적고 근거를 표시해 줘.",
    "제품과 기능마다 문서를 하나씩 만들어 줘. 같은 내용은 한 곳에만 적고 서로 연결해 줘.",
    "바뀐 자료를 바탕으로 문서를 고쳐 줘. 변경이 없으면 기존 자료로 내용을 다시 검토하고 근거가 있는 부분만 고쳐 줘."],
  ask: ["지난 24시간 동안 받은 메일을 주제별로 요약해 줘. 회신이 필요한 일과 기한, 근거 메일을 함께 적어 줘.",
    "지난 실행 이후 바뀐 자료를 요약해 줘. 변경이 없으면 기존 자료에서 확인할 점을 정리해 줘.",
    "이번 주에 눈에 띄는 변화와 그 근거를 표로 정리해 줘.",
    "자료에서 서로 어긋나는 내용이 있는지 찾아서 알려 줘."],
  digest: ["지난 실행 뒤 바뀐 구독 내용을 요약해 줘. 변경이 없으면 기존 구독 내용을 요약해 줘.",
    "바뀐 내용에서 확인할 일을 골라 줘. 변경이 없으면 기존 구독 문서에서 남은 일을 찾아 줘."],
};

let app = null, box = null, hooks = null;
let list = null, listError = null;  // GET /sched
let options = null;  // GET /sched/options, read when a form is opened
let capDraft = null;
let cap = null;  // GET /api/sched/settings
let jobId = null, jobTab = "runs";
let detail = null, detailError = null;  // GET /sched/{jid}
let form = null;  // the 설정 form of the job page, kept while it is typed in
let open = new Map();  // proposal id -> {shown, full, node, error}
let undone = new Map();  // run id -> what 되돌리기 did
let applied = null;  // what 모두 적용 did
let runningNames = new Map();  // job id -> name, of the jobs seen running
let active = false;
let timer = null, watchUntil = 0, seq = 0;
let note = null, pageBox = null, live = null, said = "";

export function init(given, container, given_hooks) {
  app = given;
  box = container;
  hooks = given_hooks;
  live = h("p", { class: "ag-live", role: "status", "aria-live": "polite" });
  pageBox = h("div", { class: "ag-page" });
  note = h("p", { class: "ag-note", hidden: true });
  box.append(note, live, pageBox);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && active) load();
  });
}

export function reset() {
  leave();
  seq += 1;
  list = listError = options = cap = capDraft = detail = detailError = form = null;
  jobId = null;
  jobTab = "runs";
  open = new Map();
  undone = new Map();
  applied = null;
  runningNames = new Map();
  said = "";
  if (pageBox) { fill(pageBox); fill(live); note.hidden = true; }
}

export function enter(job, sub) {
  active = true;
  if (job !== jobId) {
    detail = detailError = form = applied = null;
    open = new Map();
    undone = new Map();
  }
  jobId = job;
  jobTab = ["runs", "proposals", "settings"].includes(sub) ? sub : "runs";
  paint();
  load();
}

export function leave() {
  active = false;
  clearTimeout(timer);
  timer = null;
}

const api = (path, method, body) => app.api(`${app.base()}${path}`, method, body);
const jobPath = (id) => `/sched/${encodeURIComponent(id)}`;
const say = (text) => { said = text; live.textContent = text; };
const kindLabel = (id) => list?.kinds.find((k) => k.id === id)?.label || id;
const goList = () => app.go("agent", app.state.id, { tab: "jobs" });
const goJob = (id, sub) => app.go("agent", app.state.id, { tab: "jobs", job: id, sub: sub || "runs" });

// --- loading and polling -----------------------------------------------------------------------

async function load() {
  if (!app.state.id) return;
  const turn = ++seq, base = app.base(), wanted = jobId;
  clearTimeout(timer);
  try {
    const [found, settings, job] = await Promise.all([api("/sched"), app.api("/api/sched/settings").catch(() => null),
      wanted ? api(jobPath(wanted)).catch((error) => error) : null]);
    if (turn !== seq || base !== app.base()) return;
    list = found;
    listError = null;
    if (settings) cap = settings;
    if (wanted) {
      if (job instanceof Error) detailError = job;
      else {
        detail = job;
        detailError = null;
      }
    }
  } catch (error) {
    if (turn !== seq || base !== app.base()) return;
    listError = error;
  }
  announceRuns();
  paint();
  again();
}

const isRunning = (job) => !!job.status.running || ["running", "waiting"].includes(job.status.state);
const views = () => [...(list?.jobs || []), ...(detail ? [detail.job] : [])];

// Says once that a run ended; the screen's own words for the result.
function announceRuns() {
  const now = new Map(views().filter(isRunning).map((job) => [job.id, job.name]));
  for (const job of views()) {
    if (runningNames.has(job.id) && !now.has(job.id)) {
      say(`${job.name}: ${job.status.last_run?.word || "실행이 끝났습니다"}`);
      runningNames.delete(job.id);
      hooks.changed();
    }
  }
  runningNames = now;
}

function again() {
  clearTimeout(timer);
  if (!active || app.state.view !== "agent" || document.hidden) return;
  const watching = views().some(isRunning) || Date.now() < watchUntil;
  if (watching || listError || views().some((job) => job.status.next_due)) {
    timer = setTimeout(load, watching ? POLL_MS : 30000);
  }
}

// --- painting ----------------------------------------------------------------------------------

export function paint() {
  if (!pageBox) return;
  note.textContent = !jobId && list?.note ? list.note : "";
  note.hidden = !note.textContent;
  if (live.textContent !== said) live.textContent = said;
  if (listError && !list) {
    fill(pageBox, errorCallout(listError, "예약 작업을 불러오지 못했습니다."),
      btn("다시 보기", load, { kind: "small", attrs: { "data-key": "job-reload" } }));
  } else if (!list) {
    fill(pageBox, skeleton());
  } else if (jobId) {
    paintJob();
  } else {
    paintList();
  }
}

function paintList() {
  const add = btn("새 예약 작업", (e) => openNew(e.currentTarget), { kind: "primary", glyph: "plus", attrs: { "data-key": "job-new" } });
  fill(pageBox,
    listError && errorCallout(listError),
    list.jobs.length === 0
      ? emptyState({ glyph: "clock", title: "아직 예약 작업이 없습니다", actions: add })
      : [h("div", { class: "row ag-toolbar" }, add), h("ul", { class: "ag-list", "aria-label": "예약 작업 목록" }, list.jobs.map(jobRow))],
    cap && capForm());
}

const stateChip = (status) => h("span", { class: `chip ${TONES[status.state] || ""}`.trim() }, status.word);

// 병렬 일꾼: the crew's line ('일꾼 3/4 · 작성 중 · 끝 5/12') and what each worker is doing (askdb/subwork.py).
function workerList(crew) {
  const busy = (crew.items || []).filter((item) => item.state === "running" || item.state === "failed");
  return h("div", { class: "ag-workers", "data-key": "ag-workers" },
    h("p", { class: "small num", role: "status" }, crew.line),
    busy.length > 0 && h("ul", { class: "small muted ag-worker-list" },
      busy.slice(0, 8).map((item) => h("li", null,
        `${item.label} · ${item.state === "running" ? (item.role_word || "진행") + " 중" : item.state_word}`))));
}

// Schedules use the server PC's wall clock even for a browser in a different zone.
const localTime = (stamp) => stamp ? `${stamp.slice(0, 10)} ${stamp.slice(11, 19)} (UTC${stamp.slice(19)})` : "";

function resultLink(result, key) {
  if (!result || result.undone) return null;
  if (result.chat_id) return h("a", { href: app.hashOf("ask", result.chat_id), "data-key": key }, "저장한 대화 열기");
  if (result.wiki_page) return h("a", { href: app.hashOf("wiki", { rest: result.wiki_page.split("/") }), "data-key": key }, "저장한 위키 열기");
  return null;
}

function runHint(run, kind, reason) {
  if (!run) return null;
  if (run.mail) {
    const { period, available, total, included, undated, unreadable, truncated } = run.mail;
    const folders = run.mail.excluded_folders || 0;
    const outside = available - total - undated - folders;
    // A clipped excerpt still counts as read. Only count whole messages omitted by the limit here.
    const limited = total - included - unreadable;
    const excluded = [
      folders > 0 && `보낸 편지함 등 ${num(folders)}통`,
      outside > 0 && `기간 밖 ${num(outside)}통`,
      undated > 0 && `날짜 미상 ${num(undated)}통`,
      unreadable > 0 && `본문 없음 또는 읽기 실패 ${num(unreadable)}통`,
      truncated && limited > 0 && `분량 제한 ${num(limited)}통`,
    ].filter(Boolean);
    return h("div", { class: "small ag-run-hint ag-mail" },
      h("p", { class: "num" }, h("strong", null, `메일 본문 ${num(included)}통 발췌`),
        ` · ${period} · 기간 내 ${num(total)}통 · 동기화 ${num(available)}통`),
      excluded.length > 0 && h("p", { class: "num" }, `제외 · ${excluded.join(" · ")}`),
      truncated && h("p", null, limited > 0 ? "기간을 나눠 실행하면 더 많은 메일을 확인할 수 있습니다."
        : "분량 제한으로 긴 메일은 본문 일부만 읽었습니다."),
      run.result === "ok" && total === 0 && h("p", null, "해당 기간에 받은 메일이 없습니다. 마지막 동기화 시각을 확인하세요."));
  }
  const message = run.reused ? "변경 사항이 없어 기존 자료로 다시 실행했습니다."
    : run.result === "nothing" && !run.error && !reason ? (kind === "digest"
      ? "새로 처리할 구독 문서가 없었습니다. 다시 실행하면 기존 구독 자료도 요약합니다."
      : "새로 처리할 자료가 없었습니다. 다시 실행하면 기존 자료도 확인합니다.")
    : "";
  return message && h("p", { class: "small ag-run-hint" }, message);
}

function statusLine(job) {
  const { status } = job;
  const running = status.running;
  const { chat_folder: chat, wiki_folder: wiki } = job.target;
  const location = chat ? `대화 / ${status.chat_path || chat}` : `위키 / ${wiki}`;
  const suggested = !chat && job.kind !== "ask" && job.mode === "suggest";
  return h("div", { class: "ag-status" },
    h("p", { class: "small num" }, status.next_due ? status.line.replace(/ · (다음 .*|곧 시작)$/, "") : status.line),
    status.next_due && h("p", { class: "small muted num", "data-key": "job-next" },
      `${status.catching ? "놓친 실행 보충" : "다음 실행"} ${localTime(status.next_due)}`),
    h("div", { class: "small ag-destination" },
      h("span", null, `${suggested ? "제안 검토 후 저장" : "자동 저장"} · ${location}`),
      !isRunning(job) && resultLink(status.last_run, `job-${job.id}-result`)),
    !isRunning(job) && runHint(status.last_run, job.kind, status.reason),
    running && h("p", { class: "small muted num" }, running.total ? `${num(running.done)}/${num(running.total)} 단계` : "실행 중"),
    running?.workers && workerList(running.workers),
    !running && status.estimate && h("p", { class: "small muted", "data-key": "ag-estimate" }, status.estimate),
    status.reason && h("p", { class: "small ag-reason" }, status.reason));
}

function runButtons(job, prefix) {
  const running = isRunning(job);
  return [
    prefix === "jobpage" && jobTab === "settings" ? form.runTop :
    btn("지금 실행", (e) => busy(e.currentTarget, () => runNow(job)).catch(app.fail), { kind: "small", glyph: "spark",
      attrs: { "data-key": `${prefix}-run`, disabled: running, "aria-label": `${job.name} 지금 실행` } }),
    running && btn("중지", (e) => busy(e.currentTarget, () => stop(job)).catch(app.fail), { kind: "small", glyph: "stop",
      attrs: { "data-key": `${prefix}-stop`, disabled: !running, "aria-label": `${job.name} 중지` } }),
  ];
}

const enabledSwitch = (job, prefix, describedby) => switchControl({ label: "켬/끔", checked: job.enabled,
  key: `${prefix}-on`, describedby, onchange: async (value) => {
    await api(jobPath(job.id), "PATCH", { enabled: value });
    hooks.changed();
    await load();
  } });

function jobRow(job) {
  const nameId = `ag-name-${job.id}`;
  return h("li", { class: "card pad ag-row" },
    h("div", { class: "ag-rowhead" },
      h("button", { type: "button", class: "ag-name", id: nameId, "data-key": `job-${job.id}-open`, onclick: () => goJob(job.id) }, job.name),
      h("span", { class: "chip" }, kindLabel(job.kind)), stateChip(job.status)),
    statusLine(job),
    h("div", { class: "row ag-actions" }, enabledSwitch(job, `job-${job.id}`, nameId), runButtons(job, `job-${job.id}`),
      btn("설정 변경", () => goJob(job.id, "settings"), { kind: "small", attrs: { "data-key": `job-${job.id}-edit` } })));
}

async function runNow(job) {
  try {
    await api(`${jobPath(job.id)}/run`, "POST");
  } catch (error) {
    say(`${job.name} 실행을 시작하지 못했습니다. ${error.message || ""}`);
    await load();
    throw error;
  }
  watchUntil = Date.now() + WATCH_MS;
  runningNames.set(job.id, job.name);
  say(`${job.name} 실행을 시작했습니다.`);
  await load();
}

async function stop(job) {
  await api(`${jobPath(job.id)}/stop`, "POST");
  say(`${job.name} 중지를 요청했습니다.`);
  await load();
}

// The PC-wide cap of model calls a day, over all scheduled jobs.
function capForm() {
  const input = h("input", { type: "number", class: "input", id: "ag-cap", min: "1", max: "5000", step: "1",
    value: capDraft ?? String(cap.calls_day_all), "data-key": "ag-cap", oninput: () => { capDraft = input.value; } });
  const save = h("button", { type: "submit", class: "btn small", "data-key": "ag-cap-save" }, "저장");
  return h("form", { class: "card pad stack ag-cap", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    busy(save, async () => {
      cap = await app.api("/api/sched/settings", "PUT", { calls_day_all: Number(input.value) });
      capDraft = null;
      say("하루 최대 모델 호출을 저장했습니다.");
      paint();
    }).catch(app.fail);
  } },
  h("h2", { class: "section-title" }, "이 컴퓨터의 설정"),
  h("div", { class: "field" }, h("label", { for: "ag-cap" }, "하루 최대 모델 호출 (모든 예약 작업)"),
    h("div", { class: "row" }, input, save)));
}

// --- the form (새 예약 작업 and 설정), design §2.1 items 1-8 -------------------------------------

function blank(defaults) {
  const kind = list.kinds.some((k) => k.id === "ask" && k.ready) ? "ask" : list.kinds.find((k) => k.ready)?.id || "";
  return { name: "", enabled: true, model: "", keep: 30, kind, instruction: "", sources: [], wiki: [], subs: [], folder: "",
    askWiki: false, digestChat: false, chatId: "", wikiPick: "",
    chat: defaults.target_chat, same_chat: false, every: "24h", at: "07:00", day: 0, hours: 3, limit: false,
    since: "07:00", until: "22:00", catch_up: true, mode: "suggest", connection: "", budget: { ...defaults.budget } };
}

function fromJob(job) {
  const when_ = job.when, window_ = when_.window;
  return { ...blank(list.defaults), model: job.model || "", keep: job.keep, name: job.name, kind: job.kind, instruction: job.instruction,
    askWiki: !!job.target.wiki_folder, digestChat: job.kind === "digest" && !!job.target.chat_folder,
    chatId: job.target.chat_folder_id || "", wikiPick: options.wiki_folders.includes(job.target.wiki_folder) ? job.target.wiki_folder : "",
    sources: [...job.inputs.sources], wiki: [...job.inputs.wiki], subs: [...job.inputs.subs], folder: job.target.wiki_folder || "",
    chat: job.target.chat_folder || list.defaults.target_chat, same_chat: !!job.same_chat, every: when_.every,
    at: when_.at || "07:00", day: when_.day ?? 0, hours: when_.hours ?? 3, limit: !!window_, since: window_?.from || "07:00",
    until: window_?.to || "22:00", catch_up: when_.catch_up, connection: job.connection || "",
    // Creating a new answer note never grants permission to auto-edit existing pages after switching tasks.
    mode: job.kind === "ask" && job.target.wiki_folder ? "suggest" : job.mode,
    budget: { ...job.budget } };
}

const isDigest = (kind) => kind === "digest";  // reads subscriptions and nothing else (§9.4)
const writesChat = (v) => (v.kind === "ask" && !v.askWiki) || (isDigest(v.kind) && v.digestChat);
const selectedChat = (v) => options.chat_folders?.find((folder) => folder.id === v.chatId);
const missingChat = "저장할 대화 폴더를 찾을 수 없습니다. 다른 폴더를 선택하세요.";
const folderDefault = (v) => `${list.defaults.target_wiki}/${v.name.trim() || "<이름>"}`;

// The `when` of the contract: only what the chosen interval uses.
export function whenOf(v) {
  return { every: v.every, at: FIXED.has(v.every) ? v.at : null, day: v.every === "weekly" ? Number(v.day) : null,
    hours: v.every === "custom" ? Number(v.hours) : null,
    window: v.every !== "off" && !FIXED.has(v.every) && v.limit ? { from: v.since, to: v.until } : null,
    catch_up: v.catch_up };
}

function targetOf(v) {
  if (!writesChat(v)) return { wiki_folder: v.wikiPick || v.folder.trim() || `${list.defaults.target_wiki}/${v.name.trim()}`, chat_folder: null };
  if (!v.chatId) return { wiki_folder: null, chat_folder: v.chat.trim() || list.defaults.target_chat };
  const folder = selectedChat(v);
  if (!folder) throw new Error(missingChat);
  return { wiki_folder: null, chat_folder: folder.title, chat_folder_id: folder.id };
}

function bodyOf(v, creating) {
  // Subscription consent is not permission to send the entire project to a model.
  if (!isDigest(v.kind) && v.subs.length && !v.sources.length && !v.wiki.length) {
    throw new Error("구독 요약에서 전환할 때는 읽을 자료나 위키 폴더를 선택하세요.");
  }
  const body = { kind: v.kind, model: v.model.trim() || null, keep: Number(v.keep), name: v.name.trim(), instruction: v.instruction,
    inputs: isDigest(v.kind) ? { sources: [], wiki: [], subs: v.subs } : { sources: v.sources, wiki: v.wiki, subs: [] },
    target: targetOf(v), when: whenOf(v), mode: v.kind === "ask" && v.askWiki ? "auto" : v.mode,
    connection: v.connection || null, same_chat: writesChat(v) && v.same_chat,
    budget: { ...v.budget } };
  // Existing jobs have an immediate on/off switch, independent of the settings draft.
  return creating ? { ...body, enabled: v.enabled } : body;
}

export const particle = (word) => {
  const code = word.charCodeAt(word.length - 1) - 0xac00;
  if (code < 0 || code > 11171) return "(으)로";
  return code % 28 === 0 || code % 28 === 8 ? "로" : "으로";
};

export const field = (id, label, control, help) => h("div", { class: "field" }, h("label", { for: id }, label), control,
  help && h("p", { class: "help" }, help));
export const group = (legend, ...children) => h("fieldset", { class: "ag-group" }, h("legend", null, legend), ...children);

export function check(key, label, checked, onchange, { disabled = false } = {}) {
  return h("label", { class: "check" }, h("input", { type: "checkbox", checked, disabled, "data-key": key,
    onchange: (e) => onchange(e.target.checked) }), h("span", null, label));
}

const toggle = (values, value, on) => (on ? [...values.filter((v) => v !== value), value] : values.filter((v) => v !== value));

// The 언제 control, used by the job form and by 구독 (agentsubs.js). `v` holds every, at, day, hours, limit,
// since, until, catch_up and is changed in place; whenOf(v) is the body.
export function scheduleControl(v, p, onEveryChange) {
  const schedule = h("div", { class: "stack" });
  const time = (key, name, label) => h("input", { type: "time", class: "input", id: `${p}-${key}`, value: v[name],
    "data-key": `${p}-${key}`, "aria-label": label, oninput: (e) => { v[name] = e.target.value; } });

  const paintSchedule = () => {
    const interval = v.every !== "off" && !FIXED.has(v.every);
    const every = h("select", { class: "input", id: `${p}-every`, "data-key": `${p}-every`,
      onchange: (e) => { v.every = e.target.value; paintSchedule(); onEveryChange?.(); } },
    EVERY.map(([value, label]) => h("option", { value, selected: value === v.every }, label)));
    const day = h("select", { class: "input", id: `${p}-day`, "data-key": `${p}-day`, onchange: (e) => { v.day = Number(e.target.value); } },
      DAYS.map((label, i) => h("option", { value: String(i), selected: i === Number(v.day) }, label)));
    const hours = h("input", { type: "number", class: "input", id: `${p}-hours`, min: "1", max: String(MAX_HOURS), step: "1",
      value: String(v.hours), "data-key": `${p}-hours`, oninput: (e) => { v.hours = e.target.value; } });
    fill(schedule,
      h("div", { class: "row ag-inline" }, field(`${p}-every`, "주기", every),
        v.every === "weekly" && field(`${p}-day`, "요일", day),
        FIXED.has(v.every) && field(`${p}-at`, "시각", time("at", "at", "시각")),
        v.every === "custom" && field(`${p}-hours`, "시간 (1–168)", hours)),
      interval && check(`${p}-limit`, "실행 시간대 제한", v.limit, (on) => { v.limit = on; paintSchedule(); }),
      interval && v.limit && h("div", { class: "row ag-inline" }, field(`${p}-since`, "부터", time("since", "since", "시작 시각")),
        field(`${p}-until`, "까지", time("until", "until", "끝 시각"))),
      v.every !== "off" && check(`${p}-catch`, "꺼져 있던 동안 놓친 실행은 시작할 때 한 번 실행", v.catch_up, (on) => { v.catch_up = on; }));
  };

  paintSchedule();
  return schedule;
}

// `p`: the prefix of the ids (two forms never share one).
function jobFields(v, p, editing = null) {
  const creating = !editing;
  const hint = h("div", { class: "stack", role: "status", "data-key": `${p}-schedule-hint` });
  const paintScheduleHint = () => {
    // The switch takes effect immediately. Use live state without replacing the unsaved schedule.
    const enabled = creating ? v.enabled : detail.job.enabled;
    const messages = [];
    if (!enabled) messages.push(creating ? "예약이 꺼져 있습니다. 자동 실행하려면 ‘예약 사용’을 선택하세요."
      : "예약이 꺼져 있습니다. ‘저장 후 지금 실행’은 한 번만 실행합니다. 자동 실행하려면 위의 ‘켬/끔’을 켜세요.");
    else if (!creating && detail.job.status.state === "paused") {
      messages.push("오류를 해결한 뒤 ‘저장 후 지금 실행’에 성공하면 일시 정지가 해제됩니다.");
    }
    if (v.every === "off") messages.push("‘직접 실행할 때만’으로 설정되어 있습니다. 자동 실행하려면 ‘언제’에서 주기를 바꿔 저장하세요.");
    if (hint.textContent === messages.join("")) return;
    fill(hint, messages.length > 0 && callout("warn", messages.map((msg) => h("p", { class: "message" }, msg))));
  };
  if (editing) editing.paintScheduleHint = paintScheduleHint;
  paintScheduleHint();
  const target = h("div", { class: "stack" }), schedule = scheduleControl(v, p, paintScheduleHint);
  const warning = h("div", { class: "stack" }), summary = h("p", { class: "ag-summary", role: "status" });
  const limits = list.limits || { instruction: 4000 };

  const paintSummary = () => {
    const found = v.connection ? options.connections.find((c) => c.id === v.connection) : options.default_connection;
    summary.textContent = v.connection && !found ? "저장한 연결을 사용할 수 없습니다." : found?.name ? `자료 조각과 지시가 ${found.name}${particle(found.name)} 전송됩니다.`
      : "자료 조각과 지시가 설정에서 정한 AI 연결로 전송됩니다.";
    fill(warning, v.connection && !found && callout("warn", "저장한 연결이 꺼져 있습니다. 다른 연결을 고르세요."),
      found && (!found.ready || found.reason) && callout(found.ready ? "warn" : "crit",
        h("p", { class: "message" }, found.reason || "아래 AI 연결에서 사용 가능한 연결을 고르세요."),
        { head: !found.ready && "현재 연결로 예약 작업을 실행할 수 없습니다" }));
  };

  const pathHint = (path) => path?.length > 15 ? `선택한 위치 · ${path}` : "";
  const paintTarget = () => {
    const chat = writesChat(v);
    const ask = v.kind === "ask";
    mode.hidden = chat || ask;
    keep.hidden = !chat;
    const choice = ask ? h("div", { class: "ag-save-choice", role: "radiogroup", "aria-label": "자동 저장 위치" },
      [["chat", "대화"], ["wiki", "위키"]].map(([value, label]) => h("label", { class: "check" },
        h("input", { type: "radio", name: `${p}-save`, value, checked: chat === (value === "chat"),
          "data-key": `${p}-save-${value}`, onchange: () => { v.askWiki = value === "wiki"; paintTarget(); } }), label)))
      : isDigest(v.kind) && check(`${p}-digest-chat`, "대화에 저장", v.digestChat, (on) => { v.digestChat = on; paintTarget(); });
    if (chat) {
      const folders = options.chat_folders || [];
      const current = selectedChat(v);
      const paths = new Map();
      for (const { path } of folders) paths.set(path, (paths.get(path) || 0) + 1);
      const label = (f) => paths.get(f.path) > 1 ? `${f.path} (${f.id})` : f.path;
      const picker = h("select", { class: "input", id: `${p}-chat-picker`, "data-key": `${p}-chat-picker`,
        onchange: (e) => { v.chatId = e.target.value; paintTarget(); } },
      h("option", { value: "", selected: !v.chatId }, "최상위 폴더 이름 직접 입력"),
      v.chatId && !current && h("option", { value: v.chatId, selected: true, disabled: true }, `${v.chat} (찾을 수 없음)`),
      folders.map((f) => h("option", { value: f.id, selected: f.id === v.chatId }, label(f))));
      fill(target, choice, (folders.length > 0 || v.chatId) && field(`${p}-chat-picker`, "대화 폴더", picker, current && pathHint(label(current))),
        v.chatId && !current && callout("crit", missingChat),
        !v.chatId && field(`${p}-chat`, "최상위 대화 폴더 이름", h("input", { type: "text", class: "input", id: `${p}-chat`,
          value: v.chat, maxlength: "60", placeholder: list.defaults.target_chat, "data-key": `${p}-chat`,
          oninput: (e) => { v.chat = e.target.value; } }), "같은 이름의 최상위 폴더가 없으면 저장할 때 만듭니다."),
        check(`${p}-same`, "한 대화에 이어서 쓰기", v.same_chat, (on) => { v.same_chat = on; }),
        h("p", { class: "help" }, "선택을 해제하면 실행할 때마다 새 대화를 만듭니다."));
    } else {
      const picker = h("select", { class: "input", id: `${p}-wiki-picker`, "data-key": `${p}-wiki-picker`,
        onchange: (e) => { v.wikiPick = e.target.value; paintTarget(); } },
      h("option", { value: "", selected: !v.wikiPick }, "폴더 경로 직접 입력"),
      options.wiki_folders.map((f) => h("option", { value: f, selected: f === v.wikiPick }, f)));
      const input = h("input", { type: "text", class: "input", id: `${p}-folder`, value: v.folder, maxlength: "200",
        placeholder: folderDefault(v), "data-key": `${p}-folder`, oninput: (e) => { v.folder = e.target.value; } });
      fill(target, choice,
        options.wiki_folders.length > 0 && field(`${p}-wiki-picker`, "위키 폴더", picker, pathHint(v.wikiPick)),
        !v.wikiPick && field(`${p}-folder`, "위키 폴더 경로", input, "예) 업무/메일 요약. 없는 폴더는 만들고, 비우면 백과/<작업 이름>에 씁니다."),
        ask && h("p", { class: "help" }, "실행할 때마다 새 위키 노트에 답변을 자동 저장합니다. 기존 노트는 그대로 둡니다."));
    }
  };

  const kindHelp = h("p", { class: "help ag-kind-help" });
  function explainKind() {
    kindHelp.textContent = isDigest(v.kind) ? "변경이 없으면 동의한 기존 구독 문서로 요약합니다. 이 PC의 메일을 읽으려면 ‘질문·요약 자동 저장’을 선택하세요."
      : v.kind === "ask" ? "매번 질문에 새로 답하고 선택한 대화 또는 위키 폴더에 저장합니다."
      : "변경이 없어도 기존 자료로 정리합니다. 메일 요약도 처리하며 ‘제안만’이면 결과를 제안에서 검토합니다.";
  }
  explainKind();
  const kinds = group("무엇을", list.kinds.map((kind) => h("label", { class: "check" },
    h("input", { type: "radio", name: `${p}-kind`, value: kind.id, checked: kind.id === v.kind, disabled: !kind.ready,
      "data-key": `${p}-kind-${kind.id}`, onchange: () => { v.kind = kind.id; explainKind(); paintStarts(); paintTarget(); paintRead(); } }),
    h("span", null, kind.label, !kind.ready && kind.reason && h("span", { class: "help" }, ` · ${kind.reason}`)))),
  kindHelp,
  field(`${p}-name`, "작업 이름", h("input", { type: "text", class: "input", id: `${p}-name`, value: v.name, maxlength: "60",
    autocomplete: "off", "data-key": `${p}-name`, oninput: (e) => {
      v.name = e.target.value;
      const folder = target.querySelector(`#${p}-folder`);
      if (folder) folder.placeholder = folderDefault(v);
    } })));

  const counter = h("p", { class: "help num ag-count" });
  const count = () => { counter.textContent = `${num(v.instruction.length)} / ${num(limits.instruction)}자`; };
  const text = h("textarea", { class: "input ag-instruction", id: `${p}-text`, rows: "6", maxlength: String(limits.instruction),
    "data-key": `${p}-text`, oninput: (e) => { v.instruction = e.target.value; count(); } }, v.instruction);
  count();
  const starts = h("div", { class: "ag-starts", role: "group", "aria-label": "시작 문장" });
  const paintStarts = () => fill(starts, (STARTS[v.kind] || STARTS.encyclopedia).map((start, i) => btn(start, () => {
    text.value = v.instruction = (v.instruction.trim() ? `${v.instruction.trimEnd()}\n${start}` : start).slice(0, limits.instruction);
    count();
    text.focus();
  }, { kind: "quiet small ag-start", attrs: { "data-key": `${p}-start-${i}` } })));

  const readBox = h("div", { class: "stack" });
  const missing = (key, items, known) => items.filter((item) => !known.includes(item)).map((item) =>
    check(`${p}-lost-${key}-${item}`, `${item} (찾을 수 없음 · 선택을 해제하세요)`, true,
      (on) => { v[key] = toggle(v[key], item, on); }));
  const paintRead = () => fill(readBox, ...(isDigest(v.kind) ? [
    missing("subs", v.subs, options.subs.map((s) => s.id)),
    options.subs.length > 0 ? h("div", { class: "ag-checks", role: "group", "aria-label": "구독" },
      h("p", { class: "help" }, SUBS_NOTE),
      options.subs.map((sub, i) => check(`${p}-sub-${i}`, sub.name, v.subs.includes(sub.id),
        (on) => { v.subs = toggle(v.subs, sub.id, on); }, { disabled: !sub.ai_ok && !v.subs.includes(sub.id) })))
      : h("p", { class: "help" }, "읽을 구독이 아직 없습니다. 내 구독에서 추가하세요."),
  ] : [
    v.kind === "ask" && h("p", { class: "help" }, v.subs.length
      ? "구독 대신 읽을 자료나 위키 폴더를 선택하세요."
      : "선택하지 않으면 프로젝트 전체를 사용합니다."),
    h("p", { class: "help" }, "메일을 요약하려면 ‘자료’에서 메일 자료를 등록하고 예약 시각 전에 동기화하세요. "
      + "‘지난 24시간’ 요약을 오전 7시에 실행하면 전날 오전 7시부터 실행 직전까지 받은 메일을 읽습니다."),
    missing("sources", v.sources, options.sources.map((s) => s.name)),
    missing("wiki", v.wiki, options.wiki_folders),
    options.sources.length > 0 && h("div", { class: "ag-checks", role: "group", "aria-label": "자료" },
      options.sources.map((source) => check(`${p}-src-${source.name}`, source.label || source.name, v.sources.includes(source.name),
        (on) => { v.sources = toggle(v.sources, source.name, on); }))),
    options.wiki_folders.length > 0 && h("div", { class: "ag-checks", role: "group", "aria-label": "위키 폴더" },
      h("p", { class: "help" }, "위키 폴더"), options.wiki_folders.map((folder) => check(`${p}-wiki-${folder}`, folder,
        v.wiki.includes(folder), (on) => { v.wiki = toggle(v.wiki, folder, on); }))),
    !options.sources.length && !options.wiki_folders.length && h("p", { class: "help" }, "읽을 자료가 아직 없습니다."),
  ]));
  const read = group("읽을 자료", readBox);

  const mode = group("적용 방식", MODES.map(([value, label]) => h("label", { class: "check" },
    h("input", { type: "radio", name: `${p}-mode`, value, checked: value === v.mode, "data-key": `${p}-mode-${value}`,
      onchange: () => { v.mode = value; } }), h("span", null, label))),
  h("p", { class: "help" }, "대화를 만드는 작업에는 적용되지 않습니다."));

  const number = (key, name, label) => field(`${p}-${key}`, label, h("input", { type: "number", class: "input", id: `${p}-${key}`,
    min: "1", step: "1", value: String(v.budget[name] ?? ""), "data-key": `${p}-${key}`,
    oninput: (e) => { v.budget[name] = Number(e.target.value); } }));
  const keep = field(`${p}-keep`, "보관할 대화 (1~365개)", h("input", { type: "number", class: "input", id: `${p}-keep`,
    min: 1, max: 365, value: v.keep, "data-key": `${p}-keep`, oninput: (e) => { v.keep = e.target.value; } }),
    "질문 작업은 한도를 넘으면 오래된 대화부터 삭제합니다.");
  const limit = group("한도", h("div", { class: "row ag-inline" }, number("calls-run", "calls_run", "한 번에 모델 호출 (회)"),
    number("calls-day", "calls_day", "하루 모델 호출 (회)"), number("pages-run", "pages_run", "한 번에 바꿀 문서 (개)"),
    number("tokens-run", "out_tokens_run", "한 번에 출력할 토큰 (추정)"), keep));

  const select = h("select", { class: "input", id: `${p}-conn`, "data-key": `${p}-conn`,
    onchange: (e) => { v.connection = e.target.value; paintSummary(); } },
  h("option", { value: "", selected: !v.connection }, "설정에서 정한 연결"),
  v.connection && !options.connections.some((c) => c.id === v.connection) &&
    h("option", { value: v.connection, selected: true }, "저장한 연결 (사용할 수 없음)"),
  options.connections.map((c) => h("option", { value: c.id, selected: c.id === v.connection,
    disabled: !c.ready && c.id !== v.connection }, c.ready ? c.name : `${c.name} (사용할 수 없음)`)));

  paintStarts();
  paintTarget();
  paintRead();
  paintSummary();
  return h("div", { class: "stack ag-form" },
    hint,
    kinds,
    warning,
    creating && check(`${p}-enabled`, "예약 사용", v.enabled, (on) => { v.enabled = on; paintScheduleHint(); }),
    h("div", { class: "field" }, h("label", { for: `${p}-text` }, "지시"), text, counter, starts),
    read,
    group("쓸 곳", target),
    group("언제", schedule, h("p", { class: "help" }, `askdb가 실행 중인 PC의 시각(UTC${list.local_time.slice(19)})을 기준으로 합니다. 앱을 껐다면 놓친 실행 설정을 따릅니다.`)),
    mode,
    limit,
    field(`${p}-conn`, "AI 연결", select),
    field(`${p}-model`, "모델 ID (선택)", h("input", { type: "text", class: "input", id: `${p}-model`,
      value: v.model, maxlength: 200, "data-key": `${p}-model`, autocomplete: "off",
      oninput: (e) => { v.model = e.target.value; } }), "비워 두면 선택한 연결의 모델을 사용합니다."),
    summary);
}

async function openNew(button) {
  try {
    await busy(button, async () => { options = await api("/sched/options"); });
  } catch (error) {
    app.fail(error);
    return;
  }
  // The dialog opens once the button is live again, so that closing it puts the focus back there.
  button.focus();
  const v = blank(list.defaults);
  const save = h("button", { type: "submit", class: "btn primary", "data-key": "job-save" }, "저장");
  const dialog = openDialog({
    title: "새 예약 작업", wide: true, body: jobFields(v, "ag-new"),
    footer: [btn("취소", () => dialog.close()), save],
    onSubmit: () => busy(save, async () => {
      const reply = await api("/sched", "POST", bodyOf(v, true));
      dialog.close();
      const due = reply.job.status?.next_due;
      say(due ? `${reply.job.name} 작업을 만들었습니다. 다음 실행은 ${localTime(due)}입니다.` : `${reply.job.name} 작업을 만들었습니다.`);
      await load();
    }).catch((error) => dialog.setError(error)),
  });
}

// --- a job's page ------------------------------------------------------------------------------

function paintJob() {
  const back = btn("예약 작업 목록", goList, { kind: "quiet small ag-back", glyph: "left", attrs: { "data-key": "job-back" } });
  if ((detailError || listError) && !detail) {
    fill(pageBox, back, errorCallout(detailError || listError, "작업을 불러오지 못했습니다."), btn("다시 시도", load));
    return;
  }
  if (!detail || detail.job.id !== jobId) {
    fill(pageBox, back, skeleton());
    return;
  }
  const { job, proposals } = detail;
  const nameId = `ag-title-${job.id}`;
  const pane = jobTab === "runs" ? runList() : jobTab === "proposals" ? proposalList() : settingsTab();
  const tabs = [["runs", "실행 기록"], ["proposals", `제안 ${proposals.length ? num(proposals.length) : ""}`.trim()], ["settings", "설정"]];
  fill(pageBox,
    back,
    (detailError || listError) && errorCallout(detailError || listError),
    h("div", { class: "ag-rowhead" }, h("h2", { class: "ag-title", id: nameId }, job.name),
      h("span", { class: "chip" }, kindLabel(job.kind)), stateChip(job.status)),
    statusLine(job),
    h("div", { class: "row ag-actions" }, enabledSwitch(job, "jobpage", nameId), runButtons(job, "jobpage")),
    h("nav", { class: "seg fit", "aria-label": "작업 화면" }, tabs.map(([id, label]) => h("a",
      { href: app.hashOf("agent", { tab: "jobs", job: job.id, sub: id }), "aria-current": id === jobTab ? "page" : null,
        "data-key": `jobtab-${id}` }, label))),
    pane);
}

const pageLink = (page, key) => h("a", { href: app.hashOf("wiki", { rest: page.split("/") }), "data-key": key }, page);

function pageNames(word, pages, runId) {
  if (!pages.length) return null;
  const shown = pages.slice(0, PAGES_SHOWN);
  return h("p", { class: "small ag-pages" }, `${word}: `, shown.map((page, i) => [i ? ", " : "",
    pageLink(page, runId && !i ? `run-${runId}-result` : null)]),
    pages.length > shown.length && ` 외 ${num(pages.length - shown.length)}개`);
}

function runList() {
  const { job, runs } = detail;
  if (!runs.length) return h("p", { class: "help" }, "아직 실행한 적이 없습니다.");
  return h("ul", { class: "ag-list", "aria-label": "실행 기록" }, runs.map((run) => {
    const pages = run.pages, result = undone.get(run.id);
    return h("li", { class: "card pad stack ag-run" },
      h("div", { class: "ag-rowhead" },
        h("b", { class: "num" }, localTime(run.started)),
        h("span", { class: "chip" }, TRIGGERS[run.trigger] || run.trigger),
        h("span", { class: `chip ${RESULT_TONES[run.result] || ""}`.trim() }, run.word),
        run.undone && h("span", { class: "chip" }, "되돌림")),
      h("p", { class: "small muted num" }, run.chat_id ? `모델 호출 ${num(run.calls)}회` :
        [`모델 호출 ${num(run.calls)}회`, `새 문서 ${num(pages.created.length)}개`,
          `바꾼 문서 ${num(pages.updated.length)}개`, `제안 ${num(pages.proposed.length)}개`].join(" · ")),
      run.chat_id && h("p", { class: "small ag-destination" }, resultLink(run, `run-${run.id}-result`)),
      runHint(run, job.kind),
      run.delay && h("p", { class: "small muted" }, run.delay),
      run.error && h("p", { class: "small ag-reason" }, run.error),
      pageNames("새 문서", pages.created, run.id), pageNames("바꾼 문서", pages.updated), pageNames("제안", pages.proposed),
      pages.skipped.length > 0 && h("ul", { class: "ag-skipped" }, pages.skipped.map((skip, i) => h("li", { class: "row" },
        h("span", { class: "small grow" }, `${skip.page}: ${skip.reason}`),
        btn("다시 맡기기", (e) => busy(e.currentTarget, () => reclaim(job, skip.page)).catch(app.fail),
          { kind: "quiet small", attrs: { "data-key": `reclaim-${run.id}-${i}`, "aria-label": `${skip.page} 다시 맡기기` } })))),
      result && h("div", { class: "small ag-undo" },
        h("p", null, result.restored.length ? `되돌린 문서: ${result.restored.join(", ")}` : "되돌린 문서가 없습니다."),
        result.skipped.map((skip) => h("p", null, `${skip.page}: ${skip.reason}`))),
      run.can_undo && h("div", { class: "row" }, btn("되돌리기", (e) => undo(job, run, e.currentTarget),
        { kind: "small", glyph: "history", attrs: { "data-key": `undo-${run.id}` } })));
  }));
}

async function reclaim(job, page) {
  await api(`${jobPath(job.id)}/reclaim`, "POST", { page });
  say(`${page} 문서를 다시 맡겼습니다.`);
  await load();
}

async function undo(job, run, button) {
  if (!(await confirmDialog({ title: "되돌리기", text: "이 실행이 바꾼 문서를 되돌릴까요? 그 뒤에 고친 문서는 그대로 둡니다.",
    ok: "되돌리기" }))) return;
  await busy(button, async () => {
    const result = await api(`${jobPath(job.id)}/runs/${encodeURIComponent(run.id)}/undo`, "POST");
    undone.set(run.id, result);
    say(`되돌린 문서 ${num(result.restored.length)}개, 그대로 둔 문서 ${num(result.skipped.length)}개`);
    hooks.changed();
    await load();
  }).catch(app.fail);
}

// --- 제안 ---------------------------------------------------------------------------------------

const proposalPath = (jid, pid) => `${jobPath(jid)}/proposals/${encodeURIComponent(pid)}`;

function proposalList() {
  const { job, proposals } = detail;
  const all = proposals.length > 1 && h("div", { class: "row" }, btn("모두 적용", (e) => applyAll(job, e.currentTarget),
    { kind: "small", attrs: { "data-key": "apply-all" } }));
  const summary = applied && h("div", { class: "stack" },
    h("p", { class: "small" }, `적용 ${num(applied.applied)}개`),
    applied.failed.map((f) => h("p", { class: "small ag-reason" }, `${f.page}: ${f.reason}`)));
  if (!proposals.length) return h("div", { class: "stack" }, summary, h("p", { class: "help" }, "확인할 제안이 없습니다."));
  return h("div", { class: "stack" }, summary, all, h("ul", { class: "ag-list", "aria-label": "제안 목록" }, proposals.map((p) => {
    const state = open.get(p.id);
    return h("li", { class: "card pad stack ag-proposal" },
      h("div", { class: "ag-rowhead" }, h("b", null, p.title || p.page),
        h("span", { class: "chip" }, p.op === "create" ? "새 문서" : "수정"), p.stale && h("span", { class: "chip warn" }, "오래됨")),
      h("p", { class: "small muted ag-pagepath" }, p.page),
      p.why && h("p", { class: "small" }, p.why),
      state?.error && callout("warn", h("p", { class: "message" }, state.error)),
      h("div", { class: "row ag-actions" },
        btn(state?.shown ? "차이 닫기" : "차이 보기", (e) => busy(e.currentTarget, () => showDiff(job, p.id)).catch(app.fail),
          { kind: "quiet small", glyph: "diff", attrs: { "data-key": `diff-${p.id}`, "aria-expanded": String(!!state?.shown) } }),
        btn("적용", (e) => busy(e.currentTarget, () => apply(job, p)).catch(app.fail),
          { kind: "small primary", attrs: { "data-key": `apply-${p.id}`, "aria-label": `${p.title || p.page} 적용` } }),
        btn("버리기", (e) => busy(e.currentTarget, () => discard(job, p)).catch(app.fail),
          { kind: "small", attrs: { "data-key": `discard-${p.id}`, "aria-label": `${p.title || p.page} 버리기` } })),
      state?.shown && h("div", { class: "ag-diff" }, state.node || skeleton()));
  })));
}

// The wiki's own comparison of two texts, drawn by diff.js.
export async function drawDiff(full) {
  if (full.before === full.after) return h("p", { class: "help" }, "달라진 곳이 없습니다.");
  const reply = await api("/wiki/diff", "POST",
    { a: { text: full.before, name: "지금 글" }, b: { text: full.after, name: "제안" } });
  if (!reply.patch?.text) return h("p", { class: "help" }, "달라진 곳이 없습니다.");
  const node = diffView(reply.patch.text, { mode: "unified" });
  return reply.patch.truncated
    ? h("div", { class: "stack" }, h("p", { class: "help" }, "차이가 매우 길어 앞부분만 보여 줍니다."), node) : node;
}

// Reads the proposal again and draws it. `shown`: open even if it was closed.
async function refreshDiff(job, pid) {
  const full = await api(proposalPath(job.id, pid));
  const state = open.get(pid) || {};
  open.set(pid, { ...state, shown: true, node: await drawDiff(full) });
}

async function showDiff(job, pid) {
  const state = open.get(pid);
  if (state?.shown) {
    open.set(pid, { ...state, shown: false });
  } else if (state?.node) {
    open.set(pid, { ...state, shown: true });
  } else {
    await refreshDiff(job, pid);
  }
  paint();
}

async function apply(job, p) {
  try {
    await api(`${proposalPath(job.id, p.id)}/apply`, "POST");
  } catch (error) {
    if (error.code !== "changed") throw error;
    open.set(p.id, { error: error.message, shown: true });
    await refreshDiff(job, p.id);
    say(error.message);
    await load();
    return;
  }
  open.delete(p.id);
  say(`${p.page} 문서에 적용했습니다.`);
  hooks.changed();
  app.wikiChanged();
  await load();
}

async function discard(job, p) {
  await api(`${proposalPath(job.id, p.id)}/discard`, "POST");
  open.delete(p.id);
  say(`${p.page} 제안을 버렸습니다.`);
  hooks.changed();
  await load();
}

async function applyAll(job, button) {
  if (!(await confirmDialog({ title: "모두 적용", text: `제안 ${num(detail.proposals.length)}개를 모두 적용할까요?`, ok: "모두 적용" }))) return;
  await busy(button, async () => {
    applied = await api(`${jobPath(job.id)}/proposals/apply-all`, "POST");
    open = new Map();
    say(`적용 ${num(applied.applied)}개, 실패 ${num(applied.failed.length)}개`);
    hooks.changed();
    app.wikiChanged();
    await load();
  }).catch(app.fail);
}

// --- 설정 ---------------------------------------------------------------------------------------

function settingsTab() {
  const { job } = detail;
  if (!form || form.id !== job.id) {
    // Both explicit run buttons submit the same draft. Enter in a field only saves.
    const runTop = btn("저장 후 지금 실행", () => form.run.click(), { kind: "small", glyph: "spark",
      attrs: { "data-key": "jobpage-run", disabled: true } });
    form = { id: job.id, node: h("div", { class: "stack" }, skeleton()), runTop };
    buildSettings(job, form);
  }
  syncRunButtons(form);
  form.paintScheduleHint?.();
  return form.node;
}

function syncRunButtons(target) {
  target.runTop.disabled = !target.run || !!target.saving || isRunning(detail.job);
  if (target.run) target.run.disabled = target.runTop.disabled;
}

async function buildSettings(job, target) {
  try {
    options = await api("/sched/options");
  } catch (error) {
    fill(target.node, errorCallout(error), btn("다시 시도", () => buildSettings(job, target)));
    return;
  }
  if (form !== target) return;
  const v = fromJob(job);
  const problem = h("div", { "data-key": "settings-error" });
  const save = h("button", { type: "submit", class: "btn primary", "data-key": "settings-save" }, "저장");
  const remove = btn("삭제", () => removeJob(job), { kind: "danger small", glyph: "trash", attrs: { "data-key": "settings-delete" } });
  const run = target.run = btn("저장 후 지금 실행", () => submit(true), { glyph: "spark", attrs: { "data-key": "settings-run" } });
  const controls = h("fieldset", { class: "ag-group" }, jobFields(v, "ag-edit", target),
    h("div", { class: "row ag-actions" }, save, run, remove));
  syncRunButtons(target);

  function submit(start) {
    if (target !== form || target.saving || (start && isRunning(detail.job))) return;
    const base = app.base();
    busy(start ? run : save, async () => {
      target.saving = true;
      controls.disabled = true;
      target.runTop.disabled = true;
      fill(problem);
      const reply = await api(jobPath(job.id), "PATCH", bodyOf(v, false));
      if (base !== app.base() || target !== form) return;
      form = null;
      hooks.changed();
      if (start) {
        say("설정을 저장하고 실행을 요청했습니다.");
        live.scrollIntoView({ block: "nearest" });
        await runNow(reply.job);
      } else {
        say("설정을 저장했습니다.");
        toast("설정을 저장했습니다. 다음 실행부터 적용됩니다.");
        await load();
      }
    }).catch((error) => {
      if (target !== form) { app.fail(error); return; }
      fill(problem, errorCallout(error));
      problem.scrollIntoView({ block: "nearest" });
    }).finally(() => {
      if (target !== form) return;
      target.saving = false;
      controls.disabled = false;
      syncRunButtons(target);
    });
  }

  fill(target.node, h("form", { class: "stack", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    submit(false);
  } }, controls, problem));
}

async function removeJob(job) {
  if (!(await confirmDialog({ title: "예약 작업 삭제", text: `‘${job.name}’ 작업을 삭제할까요? 만든 문서는 남습니다. 제안과 실행 기록은 지워집니다.`,
    ok: "삭제", danger: true }))) return;
  try {
    await api(jobPath(job.id), "DELETE");
  } catch (error) {
    app.fail(error);
    return;
  }
  form = detail = null;
  say(`${job.name} 작업을 삭제했습니다.`);
  hooks.changed();
  goList();
}
