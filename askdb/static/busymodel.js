// What a row of a side tree says about work that is going on or waiting for the person (pure: no page, so
// that it runs in a test). A mark is {state, word, tip, since}: `state` is "running" | "queued" | "waiting" |
// "failed" | "stopped" | "idle", `since` the start in milliseconds (or null). Conversations, wiki notes and
// whatever a later job feeds in all go through the same marks; busy.js draws them.

const LIVE_RESEARCH = new Set(["running", "planning", "elsewhere"]);
const ASKING_RESEARCH = { clarifying: "조사: 범위를 정해 주세요", waiting_plan: "조사: 계획을 확인해 주세요" };

const idle = { state: "idle", word: "", tip: "", since: null };

// "45초", "1분 20초", "1시간 3분"
export function elapsedText(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  if (total < 60) return `${total}초`;
  const minutes = Math.floor(total / 60);
  if (total < 3600) return total % 60 ? `${minutes}분 ${total % 60}초` : `${minutes}분`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours}시간 ${minutes % 60}분` : `${hours}시간`;
}

const at = (iso) => {
  const ms = typeof iso === "number" ? iso : Date.parse(iso || "");
  return Number.isFinite(ms) ? ms : null;
};
const since = (ms, now) => (ms === null ? "" : elapsedText(((Number(now) || 0) - ms) / 1000));

// The research entries of one conversation: a list, one entry or nothing.
const entries = (research) => (Array.isArray(research) ? research : research ? [research] : []);

export function chatMark(node, running, research, nowMs) {
  if (running) {
    if (running.phase === "queued") {
      return { state: "queued", word: "대기", tip: `차례 기다리는 중 · 앞에 ${running.ahead || 0}개`, since: null };
    }
    const from = at(running.started_at);
    return { state: "running", word: "답변 중", tip: `답변 생성 중${from === null ? "" : ` · ${since(from, nowMs)}`}`, since: from };
  }
  const list = entries(research);
  const live = list.find((r) => LIVE_RESEARCH.has(r?.status));
  if (live) {
    const from = at(live.started_at);
    return { state: "running", word: "조사 중", tip: `조사 중${from === null ? "" : ` · ${since(from, nowMs)}`}`, since: from };
  }
  const asking = list.find((r) => ASKING_RESEARCH[r?.status]);
  if (asking) return { state: "waiting", word: "확인 필요", tip: ASKING_RESEARCH[asking.status], since: null };
  const unseen = !!node && node.type === "chat" && node.count > (node.seen ?? node.count);
  if (unseen && node.last === "error") return { state: "failed", word: "실패", tip: "답변 실패", since: null };
  if (unseen && node.last === "stopped") return { state: "stopped", word: "중지됨", tip: "중지됨", since: null };
  if (unseen && node.last === "ok") return { state: "waiting", word: "새 답", tip: "새 답변 · 아직 보지 않음", since: null };
  return { ...idle };
}

export function wikiMark(assistState, sinceIso, nowMs) {
  if (assistState === "running") {
    const from = at(sinceIso);
    return { state: "running", word: "AI 작성 중", tip: from === null ? "AI 작성 중" : `AI 작성 중 · ${since(from, nowMs)}`, since: from };
  }
  if (assistState === "ready") return { state: "waiting", word: "검토 대기", tip: "AI 제안 도착 · 검토 대기", since: null };
  if (assistState === "failed") return { state: "failed", word: "AI 실패", tip: "AI 답을 받지 못함", since: null };
  return { ...idle };
}

// counts of a list of jobs ({state: "running" | "ready" | "failed"}) for `folderMark`: ready is waiting for 검토하기
export function jobCounts(jobs) {
  const out = { running: 0, waiting: 0, failed: 0 };
  for (const job of jobs || []) {
    const kind = { running: "running", ready: "waiting", failed: "failed" }[job?.state];
    if (kind) out[kind] += 1;
  }
  return out;
}

// One line for the AI jobs of a tree ('AI 작업 3개'): {state, word, tip, since}, idle without a job. A job that waits for the
// person (a proposal to 검토하기, a new note not seen yet) is `waiting`; something that works wins over it.
export function jobsMark(jobs, nowMs) {
  const counts = jobCounts(jobs);
  const total = counts.running + counts.waiting + counts.failed;
  if (!total) return { ...idle };
  const state = counts.running ? "running" : counts.waiting ? "waiting" : "failed";
  const first = (jobs || []).filter((j) => j?.state === "running").map((j) => at(j.since)).filter((ms) => ms !== null);
  const from = first.length ? Math.min(...first) : null;
  const tip = [counts.running && `진행 중 ${counts.running}`, counts.waiting && `검토하기 ${counts.waiting}`, counts.failed && `실패 ${counts.failed}`]
    .filter(Boolean).join(" · ");
  return { state, word: `AI 작업 ${total}개`, tip: `AI 작업 ${total}개 · ${tip}${from === null ? "" : ` · ${since(from, nowMs)}`}`, since: from };
}

// Every conversation of a feed (/chats): Map id -> mark. Two windows given the same feed draw the same marks.
export function chatMarks(nodes, running, research, nowMs) {
  const runs = new Map();
  for (const item of running || []) if (item?.chat && !runs.has(item.chat)) runs.set(item.chat, item);
  const studies = new Map();
  for (const item of research || []) {
    if (!item?.chat) continue;
    if (!studies.has(item.chat)) studies.set(item.chat, []);
    studies.get(item.chat).push(item);
  }
  const out = new Map();
  for (const node of nodes || []) {
    if (node?.type !== "chat") continue;
    out.set(node.id, chatMark(node, runs.get(node.id) || null, studies.get(node.id) || null, nowMs));
  }
  return out;
}

const bucket = (state) => (state === "running" || state === "queued" ? "running" : state === "waiting" ? "waiting"
  : state === "failed" ? "failed" : null);

// folder id -> {running, waiting, failed} over everything below it. `parentOf`: id -> parent id (null at the top).
export function aggregate(parentOf, marks) {
  const out = new Map();
  for (const [id, mark] of marks || []) {
    const kind = bucket(mark?.state);
    if (!kind) continue;
    const seen = new Set([id]);
    let up = parentOf.get(id);
    while (up !== null && up !== undefined && !seen.has(up)) {
      seen.add(up);
      if (!out.has(up)) out.set(up, { running: 0, waiting: 0, failed: 0 });
      out.get(up)[kind] += 1;
      up = parentOf.get(up);
    }
  }
  return out;
}

export function folderMark(counts) {
  const { running = 0, waiting = 0, failed = 0 } = counts || {};
  const tip = [running && `진행 중 ${running}`, waiting && `확인 대기 ${waiting}`, failed && `실패 ${failed}`].filter(Boolean).join(" · ");
  const state = running > 0 ? "running" : waiting > 0 ? "waiting" : failed > 0 ? "failed" : "idle";
  const word = { running: "진행 중", waiting: "확인 대기", failed: "실패", idle: "" }[state];
  return { state, word, tip, since: null };
}

// The tab title's prefix: "● " when something waits for the person, "… " while something runs.
export function titleMark(marks) {
  const list = marks instanceof Map ? [...marks.values()] : [...(marks || [])];
  if (list.some((m) => m?.state === "waiting")) return "● ";
  if (list.some((m) => m?.state === "running" || m?.state === "queued")) return "… ";
  return "";
}

// Keys whose state changed into waiting or failed since `before` (Maps key -> state): worth one polite line.
// Nothing on the first reading (`before` null), nothing for running or idle; a key not seen before counts as idle.
export function transitions(before, after) {
  if (!before || !after) return [];
  const out = [];
  for (const [key, state] of after) {
    if (state !== "waiting" && state !== "failed") continue;
    if ((before.get(key) ?? "idle") === state) continue;
    out.push({ key, state });
  }
  return out;
}
