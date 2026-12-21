// 동기화 중에도 계속 일하기 (docs/design-work-during-sync.md): the pure part. What the banner on the data views says,
// what the pending list and the status bar count, and when a held read is asked for again. No DOM here, so a bare
// JavaScript engine runs it (tests/test_syncwork_js.py).

export const WORDS = {
  syncing: "동기화 중 · 이전 데이터로 보여 줍니다",
  swapping: "새 데이터로 바꾸는 중 · 잠시만 기다리세요",
  swapped: "새 데이터 적용됨",
  reload: "다시 불러오기",
  applied: "저장했습니다 · 다음 동기화에 반영됩니다",
  panel: "동기화 중에도 질문, 대시보드, 자료 추가를 계속할 수 있습니다.",
  followUp: "동기화 끝나면 새 자료 자동 동기화",
  followUpRunning: "바뀐 자료를 이어서 동기화하는 중",
  removeLater: "동기화 끝난 뒤 삭제",
  removeStop: "동기화를 멈추고 지우기",
  waitingChip: "동기화 대기",
};

// `sync_work` of the project payload; a server that does not send it is a project at rest.
export const workOf = (project) => project?.sync_work || null;

// The banner of a data view. `seen` is `swapped_at` as it was when the page took its data (null when none yet):
// a swap that happened after that is data the page does not show. The order matters: a swap in progress beats
// everything, a finished swap beats the sync that is still winding up (the page holds old data now).
// Returns {state, text, reload}; `when(iso)` writes the time of the last sync.
export function bannerState(work, seen = null, when = (iso) => String(iso || "")) {
  if (!work) return { state: "idle", text: "", reload: false };
  if (work.swapping) return { state: "swapping", text: WORDS.swapping, reload: false };
  if (work.swapped_at && work.swapped_at !== seen) return { state: "swapped", text: WORDS.swapped, reload: true };
  if (work.syncing) {
    const at = work.synced_at ? ` (마지막 동기화 ${when(work.synced_at)})` : "";
    return { state: "syncing", text: `${WORDS.syncing}${at}`, reload: false };
  }
  return { state: "idle", text: "", reload: false };
}

// --- the pending list ----------------------------------------------------------------------------------------

export const pendingOf = (work) => (Array.isArray(work?.pending) ? work.pending : []);
export const pendingCount = (work) => pendingOf(work).length;
export const pendingWords = (n) => `동기화 후 적용 ${n}건`;

// The status bar: "동기화 중 · 동기화 후 적용 3건"; nothing when the list is empty. Without a running sync the
// first words go (a failed item still waits for a person).
export function statusLine(work) {
  const n = pendingCount(work);
  if (!n) return null;
  return work.syncing ? `동기화 중 · ${pendingWords(n)}` : pendingWords(n);
}

// A row of the list: the label, whether it failed and what the buttons are. Only a failed item can be tried again.
export function pendingRow(item) {
  const failed = !!item?.error;
  return {
    id: item.id, label: item.label || "", at: item.at || null, failed,
    problem: failed ? `적용하지 못했습니다: ${item.error}` : "",
    actions: failed ? ["retry", "cancel"] : ["cancel"],
  };
}

export const pendingRows = (work) => pendingOf(work).map(pendingRow);

// A source in the 자료 list: the chip it wears while a sync is running or waiting. `pending` is the server's word.
export function sourceChip(source) {
  if (source?.pending === "sync") return { word: WORDS.waitingChip, tone: "warn", cancel: false };
  if (source?.pending === "remove") return { word: WORDS.removeLater, tone: "warn", cancel: true };
  return null;
}

// The pending item that queued the removal of a source (the chip's 취소 cancels it).
export const removalOf = (work, name) => pendingOf(work).find((item) => item.kind === "remove_source" && item.source === name) || null;

// The three ways out of 제거 while a sync runs, in the order the dialog shows them.
export const REMOVE_CHOICES = [
  { key: "later", label: WORDS.removeLater, primary: true, query: "" },
  { key: "stop", label: WORDS.removeStop, primary: false, query: "?stop=1" },
  { key: "cancel", label: "취소", primary: false, query: null },
];

// What an answer to a write says about when it counts. Once per action: the caller asks at the point of the write.
export const appliesLater = (reply) => !!reply && typeof reply === "object" && reply.applies === "next_sync";

// The toast for such an answer, at most once in `gap` ms (a dashboard that saves again and again says it once).
export const appliesToast = (reply, last, now, gap = 6000) => appliesLater(reply) && (!last || now - last >= gap);

// A held read that timed out (503 code "swapping") is asked for again once, after Retry-After (at most 5 s).
// Returns the wait in ms, or null when the answer is final.
export function retryDecision(status, code, retryAfter, attempt = 0) {
  if (status !== 503 || code !== "swapping" || attempt >= 1) return null;
  const seconds = Number(retryAfter);
  const wait = Number.isFinite(seconds) && seconds > 0 ? seconds : 1;
  return Math.round(Math.min(wait, 5) * 1000);
}
