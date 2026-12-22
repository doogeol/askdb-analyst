// 예상 시간 in the status bar (0.8.10, askdb/progress.py): one pill for what runs now (answers, 딥리서치, 그림 읽기,
// 위키 AI 작업). "예상 약 1분 20초 · 경과 0:35"; a range while it is uncertain; when the estimate changes the reason is
// said once (aria-live) and the last changes are in the tooltip. Nothing here ends a run by itself.
import { h, fill, btn, icon } from "./ui.js";

const FAST = 1000, IDLE = 5000;  // ms between reads while something runs / while nothing does
const ACTIONS = { stop: "중지", skip: "건너뛰기", wait: "계속 기다리기", continue: "계속" };
const KIND = { chat: "답변", research: "딥리서치", pictures: "그림 읽기", wiki: "위키 AI 작업" };
let app = null, timer = null, runs = [], seen = new Map(), pill = null, panel = null, live = null;

const clock = (s) => { s = Math.max(0, Math.floor(s)); return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

// A long research query can be quiet while it works. Keep its timing and actual stop control, including
// updated estimates, without diagnosing a failure in the pill, details, tooltip or live announcements.
function visibleRun(run) {
  if (run.kind !== "research") return run;
  return { ...run, silent_text: null,
    actions: run.actions?.filter((action) => action !== "wait" && action !== "skip"),
    reason: run.reason === "응답 없음" ? null : run.reason,
    changes: run.changes?.map((change) => change.reason === "응답 없음" ? { ...change, reason: "경과 시간 반영" } : change) };
}

function tip(run) {
  const lines = [`${KIND[run.kind] || run.kind}: ${run.text}`, `근거: ${run.basis}`];
  if (run.units) lines.push(`진행 ${run.units[0]}/${run.units[1]}`);
  for (const c of run.changes || []) lines.push(`${clock(c.at)} 예상 ${clock(c.from)} → ${clock(c.to)}: ${c.reason}`);
  return lines.join("\n");
}

async function act(run, action) {
  try {
    await app.api(`/api/progress/${encodeURIComponent(run.id)}`, "POST", { action });
  } catch (error) {
    app.fail?.(error);
  }
  read();
}

function row(run) {
  return h("li", { class: "eta-row", "data-key": `eta-${run.id}` },
    h("div", null, h("strong", null, `${KIND[run.kind] || ""} `), run.label ? h("span", { class: "eta-label" }, run.label) : null),
    h("div", { class: "eta-text" }, run.text),
    run.reason ? h("div", { class: "help" }, `예상이 바뀐 이유: ${run.reason}`) : null,
    run.silent_text ? h("div", { class: "warn", role: "status" }, run.silent_text) : null,
    run.loop_text ? h("div", { class: "warn", role: "status" }, `${run.loop_text}. 계속하면 그대로 두고, 중지하면 이 작업을 멈춥니다.`) : null,
    run.actions?.length ? h("div", { class: "actions" }, ...run.actions.filter((a) => a !== "wait" || run.silent_text)
      .map((a) => btn(ACTIONS[a], () => act(run, a), { kind: a === "stop" ? "danger small" : "quiet small", attrs: { "data-key": `eta-${a}-${run.id}` } }))) : null,
    run.changes?.length ? h("details", null, h("summary", null, `예상 변경 ${run.changes.length}번`),
      h("ul", null, ...run.changes.map((c) => h("li", null, `${clock(c.at)} · ${clock(c.from)} → ${clock(c.to)} · ${c.reason}`)))) : null);
}

function paint() {
  if (!pill) return;
  pill.hidden = !runs.length;
  if (!runs.length) { if (panel) panel.hidden = true; return; }
  const first = runs[0];
  const silent = runs.find((r) => r.loop_text || r.silent_text);
  const words = runs.length === 1 ? first.text : `${runs.length}개 진행 · ${first.text}`;
  fill(pill.querySelector(".text"), silent ? `${words} · ${silent.loop_text || silent.silent_text}` : words);
  pill.classList.toggle("warn", !!silent);
  pill.title = runs.map(tip).join("\n\n");
  pill.setAttribute("aria-label", `진행 중인 작업 ${runs.length}개. ${words}. 눌러서 자세히 봅니다`);
  for (const run of runs) {  // a new reason is said once
    const last = run.changes?.[run.changes.length - 1];
    const key = last ? `${last.at}-${last.to}` : "";
    if (key && seen.get(run.id) !== key) {
      seen.set(run.id, key);
      live.textContent = `${KIND[run.kind] || ""} 예상 시간이 바뀌었습니다: ${run.text}. ${last.reason}`;
    }
  }
  if (panel && !panel.hidden) fill(panel.querySelector("ul.eta-list"), ...runs.map(row));
}

async function read() {
  clearTimeout(timer);
  try {
    runs = ((await app.api("/api/progress")).runs || []).map(visibleRun);
  } catch {
    runs = [];  // another PC, or the server is gone: nothing to show
  }
  paint();
  timer = setTimeout(read, runs.length ? FAST : IDLE);
}

export function pokeSoon() {  // a question was just sent
  clearTimeout(timer);
  timer = setTimeout(read, 300);
}

export function indicator(given) {
  app = given;
  live = h("span", { class: "eta-live", "aria-live": "polite" });
  panel = h("div", { class: "eta-panel", id: "eta-panel", role: "dialog", "aria-label": "예상 시간", hidden: true },
    h("div", { class: "eta-head" }, h("strong", null, "예상 시간"), btn("닫기", () => { panel.hidden = true; pill.setAttribute("aria-expanded", "false"); }, { kind: "quiet small" })),
    h("ul", { class: "eta-list" }),
    h("p", { class: "help" }, "이 PC의 지난 기록으로 어림하고, 진행에 맞춰 고칩니다. 시간 제한은 설정 › 답변 › 시간 제한에서 정합니다."));
  pill = h("button", { type: "button", id: "sb-eta", class: "sem-pill", "data-key": "sb-eta", hidden: true,
    "aria-haspopup": "dialog", "aria-expanded": "false", "aria-controls": "eta-panel",
    onclick: () => { panel.hidden = !panel.hidden; pill.setAttribute("aria-expanded", String(!panel.hidden)); paint(); } },
  icon("clock", "s16"), h("span", { class: "text" }));
  document.body.append(panel);
  read();
  return h("span", { class: "eta-wrap" }, pill, live);
}
