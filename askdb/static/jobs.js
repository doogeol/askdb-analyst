// 작업: what runs in the server, on every page. A chip in the status bar (a strip at the top of the screen on a phone)
// and a panel with each running job, how far it is, its last sign of life, and the last ten that ended.
// Every job runs in the server: the page only looks at it, so moving to another menu never stops one.
import { h, icon, fill, btn, busy, callout, copyText, num, openDialog, toast, when } from "./ui.js";
import * as syncwork from "./syncwork.js";
import { WORDS as SYNC_WORDS } from "./syncworkmodel.js";

const RESULTS = { done: ["완료", "tick", "good"], failed: ["실패", "warn", "crit"], cancelled: ["중지", "stop", ""] };
const EVERY_WORD = { "1h": "1시간마다", "6h": "6시간마다", "24h": "매일" };
const SERVER = "서버에서 실행 중입니다. 다른 메뉴로 가거나 창을 닫아도 멈추지 않습니다.";
const LOCAL = "이 창이 보내는 중입니다. 다른 메뉴로 가도 계속되지만, 창을 닫거나 새로 고치면 멈춥니다.";
const LOST = "서버와 연결이 끊겼습니다";

let app, chip, drawerChip, strip;
let data = null, skew = 0, seenAt = 0, failed = false, timer = null, polling = false;
let pending = null;  // { word, at }: a start was pressed and the server has not answered yet
let known = new Map();  // key -> the running job as last seen
let boot = null, cut = [];  // jobs that were running when the server started again
const unseen = [];  // jobs that ended while the window was hidden: told once it is back
let panel = null;  // the open panel's body

export function init(given) {
  app = given;
  chip = document.getElementById("sb-jobs");
  drawerChip = document.getElementById("dr-jobs");
  strip = document.getElementById("jobstrip");
  for (const node of [chip, drawerChip, strip]) node.addEventListener("click", () => { app.closeDrawer?.(); open(); });
  document.addEventListener("syncwork:changed", () => { if (panel?.isConnected) paint(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    tellUnseen();
    poll();
  });
  addEventListener("online", () => poll());
  addEventListener("pageshow", () => poll());  // back from the cache, or a laptop that woke up
  paint();
  poll();
}

// --- reading ----------------------------------------------------------------------------------------

const running = () => data?.running || [];
const lost = () => failed || !!app?.state?.lost;  // also before init(): the title may be painted by a page's AI jobs first
const serverNow = () => Date.now() + skew;
const ago = (iso) => (iso ? Math.max(0, Math.round((serverNow() - Date.parse(iso)) / 1000)) : null);

export const elapsed = (iso) => {
  const s = ago(iso);
  if (s === null) return "";
  const m = Math.floor(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)}시간 ${m % 60}분` : m ? `${m}분 ${s % 60}초` : `${s}초`;
};

// Seconds since the job last moved, when that is longer than the server's limit; else 0.
export function stalled(job) {
  const s = ago(job?.beat_at);
  return s !== null && data && s >= data.stall ? s : 0;
}

// The running job of a kind for the open project (sync: any of its kinds).
export function jobOf(kind, project = app.state.id) {
  const kinds = kind === "sync" ? ["sync", "full", "quick", "auto", "publish"] : [kind];
  return running().find((j) => kinds.includes(j.kind) && j.project === project) || null;
}

const progressText = (job) => (job.total ? `${num(job.done || 0)}/${num(job.total)}` : "");

function delay() {
  if (app.state.ended) return 0;
  if (lost()) return 5000;
  const busy = running().length || pending || panel;
  if (busy) return document.hidden ? 3000 : 1000;
  return document.hidden ? 0 : 10000;
}

function schedule() {
  clearTimeout(timer);
  const wait = delay();
  timer = wait ? setTimeout(poll, wait) : null;
}

export async function poll() {
  if (polling) return;
  polling = true;
  clearTimeout(timer);
  try {
    const got = await app.api("/api/jobs");
    skew = Date.parse(got.now) - Date.now() || 0;
    seenAt = Date.now();
    failed = false;
    take(got);
  } catch {
    failed = true;  // a lost server has its own banner as well; the chip says it here
  } finally {
    polling = false;
    paint();
    schedule();
  }
}

// What changed since the last reading: each job that ended is told once (those that ended before the page
// was opened are only noted). Jobs that were running when the server started again are kept as cut off.
const told = new Set();
function take(got) {
  const restarted = boot && got.boot !== boot;
  const first = !data;
  boot = got.boot;
  const now = new Map(got.running.map((j) => [j.key, j]));
  if (restarted) {
    for (const [key, job] of known) {
      if (!now.has(key)) cut.push({ ...job, result: "failed", text: "서버가 다시 시작되어 이 작업은 끝났습니다. 다시 시작하세요.", ended_at: got.now });
    }
    if (cut.length) toast("서버가 다시 시작되어 진행 중이던 작업이 끝났습니다. ‘작업’에서 확인하세요.", { action: { label: "작업 보기", onclick: open } });
  }
  for (const job of [...got.recent].reverse()) {
    const key = `${job.key}|${job.ended_at}`;
    if (told.has(key)) continue;
    told.add(key);
    if (!first) tell(job);
  }
  known = now;
  data = got;
  if (pending && (Date.now() - pending.at > 15000)) pending = null;
}

function tell(job) {
  if (document.hidden) {
    unseen.push(job);
    return;
  }
  say(job);
}

function tellUnseen() {
  // One quiet line per job that ended meanwhile, in the page only (no notification asked of the system).
  for (const job of unseen.splice(0)) say(job, true);
}

function say(job, later = false) {
  const head = `${job.word}${job.project ? ` · ${app.projectName(job.project)}` : ""}`;
  const at = later ? ` · ${clockOf(job.ended_at)}에 끝남` : "";
  if (job.result === "failed") {
    toast(`${head} 실패${at} · ${job.text || "이유를 알 수 없습니다"}`, { ms: 15000, action: { label: "진단 정보 복사", onclick: () => diagnose(job) } });
  } else if (job.result === "cancelled") {
    toast(`${head} 중지됨${at}`);
  } else {
    toast(`${head} 완료${at} · ${outcome(job)}`, { ms: 8000 });
  }
  app.paintShell?.();
}

const clockOf = (iso) => (iso ? when(iso) : "");

function took(job) {
  const s = job.started_at && job.ended_at ? Math.max(0, Math.round((Date.parse(job.ended_at) - Date.parse(job.started_at)) / 1000)) : null;
  if (s === null) return "";
  const m = Math.floor(s / 60);
  return `소요 ${m ? `${m}분 ${s % 60}초` : `${s}초`}`;
}

// "표 3 · 문서 120 · 건너뜀 2 · 소요 3분 12초" or what the job said.
function outcome(job) {
  const s = job.stats || {};
  const parts = s.unchanged ? [job.text]
    : [s.tables !== undefined && `표 ${num(s.tables)}`, s.docs !== undefined && `문서 ${num(s.docs)}`,
      s.skipped !== undefined && `건너뜀 ${num(s.skipped)}`, s.reading && `읽음 ${num(s.reading.read || 0)}`, job.text];
  return [...parts, took(job)].filter(Boolean).join(" · ") || "끝났습니다";
}

// --- the chip and the title ---------------------------------------------------------------------------

// "⟳ 동기화 중 1,204/4,000 — ": put before the page title while something runs.
export function titlePrefix() {
  const job = running()[0];
  if (lost() && job) return "⚠ 연결 끊김 — ";
  if (!job) return pending ? `⟳ ${pending.word} 시작 중 — ` : "";
  const n = progressText(job);
  return `⟳ ${job.word} 중${n ? ` ${n}` : ""} — `;
}

function chipState() {
  const jobs = running();
  if (lost()) return { tone: "crit", glyph: "warn", text: jobs.length ? `${LOST} · 진행을 알 수 없음` : LOST, spin: false };
  if (!jobs.length) {
    if (pending) return { tone: "", glyph: null, text: `${pending.word} 시작하는 중…`, spin: true };
    return { tone: "quiet", glyph: "clock", text: "백그라운드 작업 없음", spin: false };
  }
  const job = jobs[0];
  const more = jobs.length > 1 ? ` 외 ${jobs.length - 1}` : "";
  const late = stalled(job);
  if (late) return { tone: "warn", glyph: "warn", text: `${job.word} · ${late}초째 진행 없음${more}`, spin: false };
  const n = progressText(job);
  return { tone: "", glyph: null, text: `${job.word} 중${n ? ` · ${n}` : ` · ${elapsed(job.started_at)}`}${more}`, spin: true };
}

function paintChip(node, s) {
  const parts = [s.spin ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(s.glyph || "clock", "s16"),
    h("span", { class: "text" }, s.text)];
  const label = `${s.text}. 작업 보기`;
  if (node.getAttribute("aria-label") !== label || node.dataset.tone !== s.tone) {
    node.replaceChildren(...parts);
    node.setAttribute("aria-label", label);
    node.setAttribute("data-tip", s.text);
    node.dataset.tone = s.tone;
  }
}

function paint() {
  if (!app || app.state.ended) return;
  const s = chipState();
  paintChip(chip, s);
  paintChip(drawerChip, s);
  strip.hidden = !(running().length || pending || lost());
  if (!strip.hidden) paintChip(strip, s);
  app.paintTitle?.();
  if (panel?.isConnected) fill(panel, panelContent());
  else panel = null;
  app.jobsChanged?.();
}

// --- starting a job: feedback before the server answers ---------------------------------------------

// Called on the press: the chip turns busy at once. `done()` when the server answered either way.
export function starting(word) {
  pending = { word, at: Date.now() };
  paint();
  return () => {
    pending = null;
    poll();
  };
}

// A refusal because something else runs: said, with the way to see it.
export function refused(error) {
  toast(`${error.message} 실행 중인 작업은 ‘작업’에서 볼 수 있습니다.`, { ms: 10000, action: { label: "작업 보기", onclick: open } });
}

// --- the panel ----------------------------------------------------------------------------------------

export function open() {
  panel = h("div", { class: "stack jobs-panel" });
  fill(panel, panelContent());
  openDialog({ title: "백그라운드 작업", body: panel, wide: true, cls: "jobs-dlg", onClose: () => { panel = null; schedule(); } });
  poll();
}

function panelContent() {
  const jobs = running();
  const ended = [...cut, ...(data?.recent || [])].slice(0, 10);
  return [
    lost() && callout("crit", h("p", null, seenAt
      ? `마지막으로 확인한 때: ${when(new Date(seenAt).toISOString())}. 아래는 그때의 모습이며, 작업이 계속되는지는 연결이 돌아와야 알 수 있습니다.`
      : "작업 목록을 받지 못했습니다."), { head: `${LOST}. askdb가 켜져 있는지 확인하세요.`,
      action: btn("다시 확인", (e) => busy(e.currentTarget, poll), { kind: "small", attrs: { "data-key": "jobs-retry" } }) }),
    h("section", { class: "stack", "aria-label": "실행 중" },
      h("h3", { class: "section-title" }, jobs.length ? `실행 중 ${jobs.length}` : "실행 중인 작업 없음"),
      !jobs.length && h("p", { class: "small muted" }, pending ? `${pending.word}: 서버에 요청을 보내는 중입니다…`
        : "동기화, 위키 만들기, 평가, 연결 테스트 같은 긴 작업이 여기에 나타납니다."),
      jobs.map(jobCard)),
    autoSection(),
    h("section", { class: "stack", "aria-label": "최근 작업" },
      h("h3", { class: "section-title" }, "최근 끝난 작업"),
      ended.length ? h("ul", { class: "jobs-recent" }, ended.map(endedRow))
        : h("p", { class: "small muted" }, "이 서버가 켜진 뒤 끝난 작업이 아직 없습니다.")),
  ];
}

function jobCard(job) {
  const late = stalled(job);
  const beat = ago(job.beat_at);
  const n = progressText(job);
  const bar = h("progress", { max: "100", "aria-label": `${job.word} 진행`, class: lost() ? "frozen" : null });
  if (job.total) bar.value = Math.min(100, (100 * (job.done || 0)) / job.total);
  const stop = job.cancel && btn("중지", (e) => busy(e.currentTarget, () => cancel(job)), { kind: "small", glyph: "stop", attrs: { "data-key": `job-stop-${job.key}` } });
  const sync = ["sync", "full", "quick", "auto", "publish"].includes(job.kind);
  const mine = sync && job.project === app.state.id;
  const goTo = job.view && job.project === app.state.id && btn("열기", () => { closePanel(); app.go(job.view); }, { kind: "quiet small" });
  return h("article", { class: `card pad stack jobcard${late ? " late" : ""}` },
    h("div", { class: "row jobhead" }, lost() ? icon("warn", "crit") : h("span", { class: "spin", "aria-hidden": "true" }),
      h("b", { class: "grow" }, `${job.word}${job.project ? ` · ${app.projectName(job.project)}` : ""}`),
      h("span", { class: "small muted num" }, job.started_at ? `${when(job.started_at)} 시작 · ${elapsed(job.started_at)}째` : "")),
    h("p", { class: "small num" }, [job.stage, n, job.source].filter(Boolean).join(" · ")),
    bar,
    job.item && h("p", { class: "small muted num jobitem" }, `지금: ${job.item}`),
    h("p", { class: "small muted num" }, beat === null ? "" : `마지막 신호 ${beat}초 전${job.alive === false ? " · 프로세스가 끝나 결과를 정리하는 중" : ""}`),
    late > 0 && callout("warn", h("p", null, `${late}초째 진행이 없습니다. 큰 파일을 읽고 있으면 오래 걸릴 수 있습니다.`
      + `${job.item ? ` 마지막: ${job.item}.` : ""} 계속 기다리거나 중지하세요.`), { head: "아직 실행 중일까요?",
      action: btn("진단 정보 복사", () => diagnose(job), { kind: "small", attrs: { "data-key": `job-diag-${job.key}` } }) }),
    h("p", { class: "small muted" }, job.local ? LOCAL : SERVER),
    job.chat !== undefined && h("p", { class: "small" }, icon(job.chat ? "chat" : "clock", "s16"),
      job.chat ? (job.swapping ? " 대화 사용 가능 · 새 자료를 반영하고 있습니다."
        : " 대화 사용 가능 · 그동안 질문은 이전 동기화 데이터로 답합니다.") : " 첫 동기화 중에도 대화할 수 있습니다. 자료를 지정한 질문은 완료 후 실행합니다."),
    sync && h("p", { class: "small", "data-key": "job-keep-working" }, icon("tick", "s16"), ` ${SYNC_WORDS.panel}`),
    mine && syncwork.pendingList(),
    (stop || goTo) && h("div", { class: "row" }, stop, goTo));
}

function endedRow(job) {
  const [word, glyph, tone] = RESULTS[job.result] || RESULTS.done;
  return h("li", null,
    h("span", { class: `chip ${tone}` }, icon(glyph), word),
    h("span", { class: "grow" }, h("b", null, `${job.word}${job.project ? ` · ${app.projectName(job.project)}` : ""}`),
      h("span", { class: "small muted num" }, ` · ${when(job.ended_at)}`),
      h("span", { class: "small num jobwhy" }, job.result === "done" ? outcome(job) : [job.text, took(job)].filter(Boolean).join(" · "))),
    job.result === "failed" && btn("진단 정보 복사", () => diagnose(job), { kind: "quiet small" }));
}

const HHMM = (iso) => {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
};

// `대기 2 · 09:00에 예약됨`: the projects whose run is due but has not started, and when it was scheduled.
export function queueLine(lines) {
  const waiting = (lines || []).filter((a) => a.waiting);
  if (!waiting.length) return "";
  const due = waiting.map((a) => a.waiting.due).filter(Boolean).sort()[0];
  return `대기 ${waiting.length}${due && HHMM(due) ? ` · ${HHMM(due)}에 예약됨` : ""}`;
}

function autoSection() {
  const lines = data?.auto || [];
  if (!lines.length) return null;
  const queue = queueLine(lines);
  return h("section", { class: "stack", "aria-label": "자동 동기화" },
    h("h3", { class: "section-title" }, "자동 동기화"),
    queue && h("p", { class: "small muted num", "data-key": "auto-queue", role: "status" }, queue),
    h("ul", { class: "jobs-recent" }, lines.map((a) => {
      const every = a.summary || `${EVERY_WORD[a.every] || a.every}${a.every === "24h" && a.at ? ` ${a.at}` : ""}`;
      const next = a.paused ? "멈춤" : a.next ? `다음 ${when(a.next)}` : "다음: 곧";
      const [word, , tone] = a.last ? (RESULTS[{ ok: "done", failed: "failed", cancelled: "cancelled" }[a.last.result]] || ["미룸", "", ""]) : [];
      return h("li", null, h("span", { class: "grow" }, h("b", null, a.project), h("span", { class: "small muted num" }, ` · ${every} · ${next}`),
        a.waiting && h("span", { class: "small num jobwhy", "data-key": "auto-waiting" }, `대기 · ${a.waiting.why || "곧 시작합니다"}`),
        h("span", { class: "small num jobwhy" }, a.last ? `지난번: ${when(a.last.ended_at)} ${word}${a.last.reason ? ` · ${a.last.reason}` : ""}` : "지난번: 아직 없음"),
        a.note && h("span", { class: "small muted num jobwhy" }, a.note)),
      a.last && h("span", { class: `chip ${tone}` }, word));
    })));
}

function closePanel() {
  const dialog = document.getElementById("dlg");
  if (panel && dialog.open) dialog.close();
}

async function cancel(job) {
  try {
    await app.api(job.cancel, "POST", job.cancel_body || {});
    toast(`${job.word} 중지를 요청했습니다.`);
  } catch (error) {
    toast(`중지하지 못했습니다: ${error.message}`);
  }
  await poll();
}

// What a person can send to whoever helps: the job as the page saw it. No secret is in it (names and counts).
function diagnose(job) {
  const lines = ["askdb 작업 진단",
    `버전: ${app.state.status?.version || "?"}`,
    `작업: ${job.word} (${job.kind})${job.project ? ` · 프로젝트 ${app.projectName(job.project)}` : ""}`,
    `시작: ${job.started_at || "?"}`, job.ended_at ? `끝: ${job.ended_at} · ${job.result}` : `경과: ${elapsed(job.started_at)}`,
    `단계: ${job.stage || "?"}`, job.total ? `진행: ${job.done}/${job.total}` : "", job.item ? `마지막 항목: ${job.item}` : "",
    job.beat_at ? `마지막 신호: ${job.beat_at} (${ago(job.beat_at)}초 전)` : "",
    job.alive === false ? "프로세스: 끝남" : job.alive ? "프로세스: 실행 중" : "",
    job.text ? `결과: ${job.text}` : "", `연결: ${lost() ? "끊김" : "정상"}`, `브라우저: ${navigator.userAgent}`];
  copyText(lines.filter(Boolean).join("\n"), null, "진단 정보를 복사했습니다. 문제를 알릴 때 붙여 넣으세요.");
}
