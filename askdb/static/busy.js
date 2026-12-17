// The small mark that says a row is working, waits for an answer or failed (marks: busymodel.js, look: busy.css).
// The box is always 12 x 12 so that nothing moves when a mark comes or goes, and it is changed in place so that
// a turning ring is never restarted by a repaint that says the same thing.
import { h, icon } from "./ui.js";

const SHAPES = {
  running: () => [h("span", { class: "bz-ring" }), h("span", { class: "bz-dots" }, h("i"), h("i"), h("i"))],
  waiting: () => [h("span", { class: "bz-pulse" })],
  queued: () => [icon("queue", "bz-icon")],
  failed: () => [icon("warn", "bz-icon")],
  stopped: () => [h("span", { class: "bz-sq" })],
};

const NAMES = Object.keys(SHAPES);

// Puts `mark` into `slot` (a `.bz`). Same state: nothing is touched, so a running animation goes on.
export function setGlyph(slot, mark) {
  const state = NAMES.includes(mark?.state) ? mark.state : "idle";
  if (slot.dataset.bz !== state) {
    slot.dataset.bz = state;
    slot.replaceChildren(...(SHAPES[state]?.() || []));
  }
  const since = state !== "idle" && Number.isFinite(mark.since) ? String(mark.since) : null;
  if ((slot.dataset.since ?? null) !== since) {
    if (since === null) delete slot.dataset.since;
    else slot.dataset.since = since;
  }
  return slot;
}

export function glyph(mark) {
  return setGlyph(h("span", { class: "bz", "data-bz": "idle", "aria-hidden": "true" }), mark);
}

// One listener for a whole tree: the title of the hovered or focused row's mark is made current, so the elapsed
// time in it is right when it is read, and no timer runs. `tipOf(row)` gives the text (or nothing).
export function liveTips(root, tipOf) {
  const refresh = (event) => {
    const row = event.target.closest?.("[data-row],.tb");
    const slot = row?.querySelector(".bz[data-since]");
    if (!slot) return;
    const tip = tipOf(row);
    if (!tip) return;
    slot.title = tip;
    if (slot.parentElement?.hasAttribute("title")) slot.parentElement.title = tip;
  };
  root.addEventListener("mouseover", refresh);
  root.addEventListener("focusin", refresh);
}

// While the page is hidden the animations stand still (busy.css).
export function watchHidden() {
  const set = () => document.documentElement.toggleAttribute("data-hidden", document.hidden);
  document.addEventListener("visibilitychange", set);
  set();
}
