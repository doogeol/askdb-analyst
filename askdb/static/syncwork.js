// 동기화 중에도 계속 일하기: what the screens show about it. The banner on the data views, the list of what waits for the
// sync to end (자료 screen, 작업 panel, status bar) and the setting of the follow-up sync. The words and the
// decisions are in syncworkmodel.js (no DOM); the data is `sync_work` of the project payload.
import { h, fill, btn, busy, openDialog, switchControl, toast, when } from "./ui.js";
import { REMOVE_CHOICES, WORDS, bannerState, pendingCount, pendingRows, pendingWords, workOf } from "./syncworkmodel.js";

let app = null;
const seenSwap = new Map();  // "project|view" -> swapped_at as it was when the view took its data

export function init(given) { app = given; }

const slot = (key) => `${app.state.id}|${key}`;
export const work = () => workOf(app.state.project);

// The view has just taken its data: a swap seen from now on is news to it.
export function seen(key) { seenSwap.set(slot(key), work()?.swapped_at ?? null); }

// The banner's state of a view as one word (a view that repaints only on a change puts it into its key).
export const stateKey = (key = "ask") => `${bannerState(work(), seenSwap.get(slot(key)) ?? null).state}`;

// One row over a data view while the data it shows is not the newest: null when there is nothing to say.
// `reload()` takes the data again (and may be async); the view's own `seen` call after it is not needed.
export function banner(key, reload) {
  const now = work();
  if (!seenSwap.has(slot(key))) seen(key);  // first look: the page shows what the project holds now
  const state = bannerState(now, seenSwap.get(slot(key)), (iso) => when(iso));
  if (state.state === "idle") return null;
  const again = state.reload && btn(WORDS.reload, (e) => busy(e.currentTarget, async () => {
    await reload();
    seen(key);
    app.render();
  }), { kind: "small", attrs: { "data-key": `sync-reload-${key}` } });
  return h("div", { class: `syncrow ${state.state}`, role: "status", "data-key": `sync-banner-${key}` },
    h("span", { class: "grow" }, state.state !== "swapped" ? h("span", { class: "spin", "aria-hidden": "true" }) : null, " ", state.text), again);
}

// --- what waits for the sync to end ---------------------------------------------------------------------------

async function changed() {
  await app.loadProject().catch(() => {});
  app.render();
  document.dispatchEvent(new Event("syncwork:changed"));
}

export async function cancelItem(id) {
  try {
    await app.api(`${app.base()}/after-sync/${encodeURIComponent(id)}`, "DELETE");
  } catch (error) {
    toast(error.message);
  }
  await changed();
}

async function retryItem(id) {
  try {
    const reply = await app.api(`${app.base()}/after-sync/${encodeURIComponent(id)}/retry`, "POST");
    if (reply.item?.error) toast(`적용하지 못했습니다: ${reply.item.error}`);
  } catch (error) {
    toast(error.message);
  }
  await changed();
}

// The list, one row for each item; null when empty. Shared by the 자료 screen, the 작업 panel and the status bar's dialog.
export function pendingList() {
  const rows = pendingRows(work());
  if (!rows.length) return null;
  return h("section", { class: "stack syncpending", "aria-label": pendingWords(rows.length), "data-key": "sync-pending" },
    h("h3", { class: "section-title" }, pendingWords(rows.length)),
    h("ul", { class: "pending-list" }, rows.map((row) => h("li", { "data-key": `pending-${row.id}` },
      h("span", { class: "grow" }, h("b", null, row.label), row.at && h("span", { class: "small muted num" }, ` · ${when(row.at)}`),
        row.failed && h("span", { class: "small pending-why", role: "alert" }, row.problem)),
      row.actions.includes("retry") && btn("다시 시도", (e) => busy(e.currentTarget, () => retryItem(row.id)),
        { kind: "small", attrs: { "data-key": `pending-retry-${row.id}` } }),
      btn("취소", (e) => busy(e.currentTarget, () => cancelItem(row.id)), { kind: "small quiet", attrs: { "data-key": `pending-cancel-${row.id}` } })))));
}

// The list in a dialog (the count in the status bar opens it); it follows the list while it is open.
export function openPending() {
  const box = h("div", { class: "stack" });
  const paint = () => fill(box, pendingList() || h("p", { class: "muted" }, "동기화 후 적용할 일이 없습니다."),
    work()?.syncing && h("p", { class: "small muted" }, WORDS.panel));
  paint();
  document.addEventListener("syncwork:changed", paint);
  openDialog({ title: pendingWords(pendingCount(work())), body: box, cls: "syncwork-dlg",
    footer: btn("자료 보기", () => { document.getElementById("dlg").close(); app.go("sources"); }, { attrs: { "data-key": "pending-sources" } }),
    onClose: () => document.removeEventListener("syncwork:changed", paint) });
}

// 동기화 끝나면 새 자료 자동 동기화: per project, on unless turned off.
export function followUpSwitch() {
  const now = work();
  return switchControl({ label: WORDS.followUp, checked: now ? now.follow_up !== false : true, key: "follow-up",
    onchange: async (on) => {
      const base = app.base();
      await app.api(`${base}/after-sync/settings`, "PUT", { follow_up: on });
      if (base === app.base()) await app.loadProject();
    } });
}

// 제거 during a sync: three ways out. Resolves "later", "stop" or null (취소).
export function removeDialog(name) {
  return new Promise((resolve) => {
    let answer = null;
    const dialog = openDialog({
      title: "자료 제거",
      body: [h("p", null, `동기화가 진행 중입니다. ‘${name}’을(를) 지금 지우면 읽고 있는 파일이 사라질 수 있습니다.`),
        h("p", { class: "small muted" }, "원본 파일은 지우지 않습니다. 기다리면 동기화가 끝난 뒤 자동으로 빠지고, 멈추면 지금 지운 뒤 새로 동기화합니다.")],
      footer: REMOVE_CHOICES.map((choice) => btn(choice.label, () => { answer = choice.key === "cancel" ? null : choice.key; dialog.close(); },
        { kind: choice.primary ? "primary" : "", attrs: { "data-key": `remove-${choice.key}`, autofocus: choice.primary ? true : null } })),
      onClose: () => resolve(answer),
    });
  });
}
