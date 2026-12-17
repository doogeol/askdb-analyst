// The AI jobs that run while the person does something else ('AI에게 시키기' of the wiki and the dashboards, 'AI로
// 정리하기' of the notes and the conversations): a small indicator in the status bar, a toast with 검토하기 when one is
// done, and per job: open, stop, throw away. The server keeps each job (GET …/ai/jobs), so it is found again after
// moving to another menu or reloading. Nothing a job made is applied here: the kind that started it opens its review.
//
// Also what this window has open (`hold`): reported to the server every few seconds, so that organising never moves
// or renames a note being edited, a conversation being read or the folder a new note is being made in.
import { h, fill, icon, iconButton, openMenu, toast, num } from "./ui.js";
import * as busymodel from "./busymodel.js";

const POLL = 1500;    // while a job runs
const IDLE = 20000;   // otherwise: a job started in another window is found
const HOLD_EVERY = 15000;
const LOST = "앱이 다시 시작되어 AI 작업의 결과가 없습니다. 다시 시키세요.";
const STAGES = { queued: "AI 차례 대기", search: "AI 자료 찾는 중", sources: "AI 자료 읽는 중", outline: "AI 개요 쓰는 중",
  retry: "AI 다시 시도 중", rest: "AI 이어 받는 중", save: "AI 노트 저장 중" };

let app = null, box = null, poller = null, ticker = null, drawn = "", holdTimer = null, holdSig = "";
const kinds = new Map();     // kind -> { name(job), open(job), word?(job), target?(job) }
const jobs = new Map();      // id -> job (with .project)
const asked = new Map();     // project -> how many times it was asked about: an older answer is dropped
const listeners = new Set();
const holds = new Map();     // key -> { project, tree, items, folders }
const windowId = Math.random().toString(36).slice(2, 12);

const url = (project, tail = "") => `${app.base(project)}/ai${tail}`;
export const stateOf = (job) => (job.lost ? "lost" : job.running ? "running" : job.result ? "ready" : "failed");
const nameOf = (job) => kinds.get(job.kind)?.name(job) || job.title || "AI 작업";
const reasonOf = (job) => (job.error || "이유를 알 수 없습니다.").split("\n")[0];

// Which jobs this browser waits for, per project: after a restart of askdb the server no longer knows them.
const remembered = () => ({ ...(app.pref("aiJobIds") || {}) });
function remember(project) {
  const all = remembered();
  const ids = [...jobs.values()].filter((j) => j.project === project && !j.lost).map((j) => j.id);
  if (JSON.stringify(all[project] || []) === JSON.stringify(ids)) return;
  if (ids.length) all[project] = ids;
  else delete all[project];
  app.setPref("aiJobIds", all);
}

export function initJobs(given) {
  app = given;
  box = h("div", { id: "aijob", role: "region", "aria-label": "AI 작업", hidden: true });
  document.body.append(box);
  const back = () => { if (!document.hidden) everyProject(); };
  document.addEventListener("visibilitychange", back);
  addEventListener("focus", back);
  new MutationObserver(() => place()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-mode"] });
  for (const project of Object.keys(remembered())) refreshJobs(project);
  schedule();
  // the conversation shown is held as the wiki's open page is (wiki.js): organising leaves it where it is
  setInterval(() => {
    const cid = app.state.view === "ask" && app.state.cid ? app.state.cid : "";
    if ((holds.get("chat-open")?.items[0] || "") !== cid) hold("chat-open", app.state.id, "chats", { items: cid ? [cid] : [] });
  }, 2000);
}

function everyProject() {
  for (const project of new Set([...[...jobs.values()].map((j) => j.project), app.state.id].filter(Boolean))) refreshJobs(project);
}

// kind: "wiki" | "dash" | "organize"; how: { name(job), open(job), word?(job) }
export function registerKind(kind, how) { kinds.set(kind, how); paint(true); }
export function onJobs(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export const jobList = (project, kind) => [...jobs.values()].filter((j) => j.project === project && (!kind || j.kind === kind));
// What the tab title says of the jobs (busymodel.titleMark): a mark per job of every project, running or waiting for the person.
export const marks = () => [...jobs.values()].map((job) => busymodel.wikiMark(stateOf(job), job.started_at, Date.now()));
export const jobById = (id) => jobs.get(id) || null;

export async function refreshJobs(project) {
  if (!project || app.state.ended) return;
  const mine = (asked.get(project) || 0) + 1;
  asked.set(project, mine);
  let now;
  try {
    now = await app.api(url(project, "/jobs"));
  } catch (error) {
    if (error.status === 404 && asked.get(project) === mine) {
      for (const job of jobList(project)) jobs.delete(job.id);
      paint();
    }
    schedule();
    return;
  }
  if (asked.get(project) !== mine) return;
  const seen = new Set();
  let recovered = 0;
  for (const found of now.jobs) {
    seen.add(found.id);
    const before = jobs.get(found.id);
    if (found.code === "stopped") { jobs.delete(found.id); continue; }
    const job = { ...found, project };
    jobs.set(found.id, job);
    if (before?.running && !found.running) arrived(job);
    // finished elsewhere (another window, before a reload, before a restart): the screen learns of it now
    if ((!before || before.running) && !found.running) kinds.get(job.kind)?.seen?.(job);
    if (!before && found.result?.recovered) recovered += 1;
  }
  if (recovered) toast(`저장되지 않은 AI 결과 ${num(recovered)}개를 복구했습니다. 노트로 저장해 두었습니다.`, { ms: 12000 });
  const expected = new Set([...jobList(project).map((j) => j.id), ...(remembered()[project] || [])]);
  let lost = 0;
  for (const id of expected) {
    if (seen.has(id)) continue;
    const before = jobs.get(id);
    if (before?.lost) continue;  // said already, kept until it is closed
    if (!(now.gone || []).includes(id) && (before?.running || before?.result || !before)) {
      jobs.set(id, { id, project, kind: before?.kind || "wiki", title: before?.title || "", lost: true });
      lost += 1;
    } else jobs.delete(id);
  }
  if (lost) toast(lost > 1 ? `${LOST} (${num(lost)}개)` : LOST, { ms: 8000 });
  remember(project);
  paint();
  schedule();
}

function arrived(job) {
  if (kinds.get(job.kind)?.arrived?.(job)) return;
  const ready = !!job.result;
  toast(ready ? `AI 제안 도착: ${nameOf(job)}` : `AI 답을 받지 못했습니다: ${nameOf(job)} — ${reasonOf(job)}`,
    { ms: ready ? 10000 : 20000, action: { label: ready ? "검토하기" : "보기", onclick: () => openJob(job) } });
}

function schedule() {
  clearTimeout(poller);
  if (!app || app.state.ended) return;
  const running = [...jobs.values()].some((job) => job.running);
  poller = setTimeout(everyProject, running ? POLL : IDLE);
}

// A job was started here: shown at once, before the next look.
export function added(project, job) {
  jobs.set(job.id, { running: true, stage: "model", started_at: new Date().toISOString(), ...job, project });
  remember(project);
  paint();
  schedule();
  app.announceJob?.(project);
}

// Throws the job away: a running one is stopped, a finished one's proposal is forgotten.
export async function discardJob(job) {
  jobs.delete(job.id);
  remember(job.project);
  paint();
  if (!job.lost) {
    try {
      await app.api(url(job.project, `/jobs/${encodeURIComponent(job.id)}/cancel`), "POST", {});
    } catch (error) {
      toast(error.message);
    }
  }
  app.announceJob?.(job.project);
  refreshJobs(job.project);
}

export async function stopJob(job) {
  await discardJob(job);
  toast("AI를 중지했습니다.");
}

export function openJob(job) {
  const state = stateOf(job);
  if (state === "lost") { toast(LOST, { ms: 8000 }); jobs.delete(job.id); paint(); return; }
  const how = kinds.get(job.kind);
  if (how) how.open(job);
  else toast("이 작업은 이 화면에서 열 수 없습니다.");
}

// --- the indicator ------------------------------------------------------------------------------------------

function place() {
  if (!box) return;
  const foot = app.state.mode === "app" ? null : document.getElementById("statusbar");
  if (foot) { if (box.parentNode !== foot) foot.insertBefore(box, foot.querySelector(".sb-tail")); }
  else if (box.parentNode !== document.body) document.body.append(box);
}

const clock = (since) => {
  const seconds = Math.max(0, Math.round((Date.now() - (Date.parse(since) || Date.now())) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

function progressOf(job) {
  const { sources, section, rest } = job.progress || {};
  const of = (pair) => `${num(pair[0])}/${num(pair[1])}`;
  return [sources && `자료 읽는 중 ${of(sources)}`, section && `${of(section)} ${job.mode === "edit" ? "부분" : "섹션"}`,
    rest && `이어 쓰는 중 ${of(rest)}`].filter(Boolean).join(" · ");
}

export function wordOf(job) {
  const state = stateOf(job);
  if (state === "running") {
    const more = progressOf(job);
    return more ? `AI ${more}` : STAGES[job.stage] || kinds.get(job.kind)?.word?.(job) || "AI 작성 중";
  }
  if (state === "ready" && job.result?.made) return "알아서 새 노트를 만들었습니다";
  if (state === "ready" && job.result?.saved) return "새 AI 노트 저장됨";
  return state === "ready" ? "AI 제안 도착" : state === "lost" ? "AI 작업이 사라짐" : "AI 답을 받지 못함";
}

function titleOf(job) {
  const project = job.project !== app.state.id && app.state.status?.projects?.find((p) => p.id === job.project);
  return [nameOf(job), project && (project.name || project.id)].filter(Boolean).join(" · ");
}

// What the sub-workers are doing: '일꾼 2/3 · 작성 중 · 끝 1/5'; "" without several of them.
const crewLine = (job) => job.progress?.workers?.line || "";

function rowOf(job) {
  const state = stateOf(job), title = titleOf(job);
  const crew = state === "running" ? crewLine(job) : "";
  const seconds = state === "running" && h("span", { class: "aj-time", "data-since": job.started_at, "aria-hidden": "true" });
  const main = h("button", { type: "button", class: "aj-main", "data-key": `aj-open-${job.id}`,
    "aria-label": `${wordOf(job)}: ${title}`,
    "data-tip": `${wordOf(job)}: ${title}${state === "failed" ? ` — ${reasonOf(job)}` : ""}${crew ? ` (${crew})` : ""}`,
    onclick: (e) => {
      if (document.documentElement.hasAttribute("data-rail") && state === "running") {  // the rail shows the glyph only
        openMenu(e.currentTarget, [{ label: `${title} 열기`, icon: "doc", onSelect: () => openJob(job) },
          { label: "AI 중지", icon: "stop", onSelect: () => stopJob(job) }]);
      } else openJob(job);
    } },
  state === "running" ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(state === "ready" ? "spark" : "warn", "s16"),
  h("span", { class: "aj-text" }, h("span", { class: "aj-word" }, wordOf(job), seconds), h("span", { class: "aj-title" }, title),
    crew && h("span", { class: "aj-title" }, crew)),
  state === "running" && job.autopilot && h("span", { class: "chip accent" }, "알아서 진행 중"));
  let side = null;
  if (state === "running") {
    side = iconButton("stop", "AI 중지", () => stopJob(job), { cls: "small aj-side" });
    side.setAttribute("data-key", `aj-stop-${job.id}`);
  } else if (state !== "ready") {
    side = iconButton("x", "지우기", () => discardJob(job), { cls: "small aj-side" });
    side.setAttribute("data-key", `aj-drop-${job.id}`);
  }
  return h("div", { class: "aj-row", "data-state": state }, main, side);
}

// Two jobs or more: one line ('AI 작업 2개 진행 중 · 결과 1개'); its menu opens, stops or throws away each.
function summaryOf(list) {
  const running = list.filter((j) => j.running).length, ready = list.filter((j) => stateOf(j) === "ready").length;
  const failed = list.length - running - ready;
  const word = [running && `AI 작업 ${num(running)}개 진행 중`, ready && `결과 ${num(ready)}개`, failed && `실패 ${num(failed)}개`]
    .filter(Boolean).join(" · ");
  const items = () => list.flatMap((job) => {
    const state = stateOf(job), title = titleOf(job);
    return [{ label: `${state === "ready" ? (job.result?.saved ? "열기" : "검토하기") : state === "running" ? "보기" : "이유 보기"}: ${title} (${wordOf(job)})`,
      icon: state === "ready" ? "spark" : state === "running" ? "doc" : "warn", onSelect: () => openJob(job) },
    state === "running" ? { label: `중지: ${title}`, icon: "stop", onSelect: () => stopJob(job) }
      : state !== "ready" ? { label: `지우기: ${title}`, icon: "x", onSelect: () => discardJob(job) } : null].filter(Boolean);
  });
  const main = h("button", { type: "button", class: "aj-main", "data-key": "aj-list", "aria-haspopup": "menu",
    "aria-label": `${word}. 목록 열기`, "data-tip": word, onclick: (e) => openMenu(e.currentTarget, items()) },
  running ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(ready ? "spark" : "warn", "s16"),
  h("span", { class: "aj-text" }, h("span", { class: "aj-word" }, word),
    h("span", { class: "aj-title" }, running ? "중지 · 결과 보기는 눌러서" : "눌러서 검토하기")));
  return h("div", { class: "aj-row", "data-state": running ? "running" : ready ? "ready" : "failed" }, main);
}

function tick() {
  for (const node of box.querySelectorAll(".aj-time")) node.textContent = ` · ${clock(node.dataset.since)}`;
}

function paint(force = false) {
  if (!box) return;
  const list = [...jobs.values()];
  const sig = JSON.stringify([app.state.id, list.map((j) => [j.project, j.id, stateOf(j), wordOf(j), nameOf(j), crewLine(j), j.autopilot === true])]);
  if (sig !== drawn || force) {
    drawn = sig;
    fill(box, list.length > 1 ? summaryOf(list) : list.map(rowOf));
    box.hidden = !list.length;
    for (const fn of listeners) fn();
  }
  place();
  tick();
  clearInterval(ticker);
  if (list.some((j) => j.running)) ticker = setInterval(tick, 1000);
}

// --- what this window has open ------------------------------------------------------------------------------

// key: who holds ("wiki-page", "wiki-new"…); tree: "wiki" | "chats" | "dashboards"; items, folders: ids of that tree.
export function hold(key, project, tree, { items = [], folders = [] } = {}) {
  if (!project || (!items.length && !folders.length)) holds.delete(key);
  else holds.set(key, { project, tree, items, folders });
  sendHolds();
}
export const release = (key) => hold(key, null, null);

function sendHolds(again = false) {
  clearTimeout(holdTimer);
  if (!app) return;
  const by = new Map();
  for (const { project, tree, items, folders } of holds.values()) {
    const trees = by.get(project) || {};
    const one = trees[tree] || (trees[tree] = { items: [], folders: [] });
    one.items.push(...items);
    one.folders.push(...folders);
    by.set(project, trees);
  }
  const sig = JSON.stringify([...by]);
  if (again || sig !== holdSig) {
    const gone = JSON.parse(holdSig || "[]").map(([p]) => p).filter((p) => !by.has(p));
    holdSig = sig;
    for (const [project, trees] of by) app.api(url(project, "/holding"), "POST", { window: windowId, trees }).catch(() => {});
    for (const project of gone) app.api(url(project, "/holding"), "POST", { window: windowId, trees: {} }).catch(() => {});
  }
  if (by.size) holdTimer = setTimeout(() => sendHolds(true), HOLD_EVERY);
}
