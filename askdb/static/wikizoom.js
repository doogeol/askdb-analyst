// Page zoom of the wiki (design wiki notepad §6): Ctrl (Cmd) + wheel or pinch, and Ctrl + / - / 0, scale the page's
// text only. One custom property on the page column, set through the CSSOM (the CSP allows that, not a style
// attribute); the style sheet puts `zoom` on the text containers, so the text reflows and the app's own bars keep
// their size. One zoom for all pages, remembered in this browser.
import { h } from "./ui.js";

const LADDER = [0.5, 0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
const LEAST = LADDER[0], MOST = LADDER[LADDER.length - 1];
const PREF = "wikiView";
const SCROLLERS = ".wk-scroll, .wk-stage, .wk-preview, .wk-text, .tw-scroll";

export const canZoom = () => typeof CSS !== "undefined" && !!CSS.supports?.("zoom", "2");

// The remembered {zoom, wrap}; anything else is the default.
export function readView(app) {
  const kept = app.pref(PREF) || {};
  const zoom = Number(kept.zoom);
  return { zoom: zoom >= LEAST && zoom <= MOST ? zoom : 1, wrap: kept.wrap !== false };
}

// `col`: the page column; `host`: where the passing "125%" is shown; `changed()`: paint what says the zoom.
export function createZoom({ app, col, host, changed }) {
  let value = readView(app).zoom;
  let saving = 0, fading = 0, started = 1;
  const cue = h("p", { class: "wk-zoomcue", "aria-hidden": "true", hidden: true });
  host.append(cue);
  // a phone's text box below 100 % would make the browser zoom the whole screen on focus
  const least = () => (app.state.mode === "app" ? 1 : LEAST);
  const word = () => `${Math.round(value * 100)}%`;
  const put = () => col.style.setProperty("--wk-zoom", String(canZoom() ? value : 1));

  // `at` {scroller, y}: what stays under the pointer (the middle of the scroller for a key).
  function set(next, at = null) {
    if (!canZoom()) return;
    const to = Math.round(Math.max(least(), Math.min(MOST, next)) * 100) / 100;
    if (to === value) return;
    const scroller = at?.scroller || col.querySelector(SCROLLERS);
    const box = scroller?.getBoundingClientRect();
    const offset = scroller ? (at?.y !== undefined ? at.y - box.top : box.height / 2) : 0;
    const top = scroller?.scrollTop || 0, from = value;
    value = to;
    put();
    if (scroller) {
      // the text box is zoomed itself, its scroll counts in its own pixels; the others hold zoomed text
      scroller.scrollTop = scroller.matches(".wk-text") ? top + offset / from - offset / to : (top + offset) * (to / from) - offset;
    }
    cue.textContent = word();
    cue.hidden = false;
    clearTimeout(fading);
    fading = setTimeout(() => { cue.hidden = true; }, 1000);
    clearTimeout(saving);
    saving = setTimeout(() => app.setPref(PREF, { ...readView(app), zoom: value }), 300);
    changed();
  }

  const step = (direction, at) => {
    const next = direction > 0 ? LADDER.find((z) => z > value + 0.001) : [...LADDER].reverse().find((z) => z < value - 0.001);
    if (next !== undefined) set(next, at);
  };

  const under = (e) => ({ scroller: e.target.closest?.(SCROLLERS), y: e.clientY });
  col.addEventListener("wheel", (e) => {
    if (!(e.ctrlKey || e.metaKey) || !canZoom()) return;
    e.preventDefault();   // the browser does not zoom the app
    if (e.deltaMode !== 0 || Math.abs(e.deltaY) >= 50) step(-Math.sign(e.deltaY), under(e));   // a mouse wheel
    else set(value * Math.exp(-e.deltaY * 0.01), under(e));                                      // a pinch
  }, { passive: false });
  // Safari tells a trackpad pinch this way
  col.addEventListener("gesturestart", (e) => { if (!canZoom()) return; e.preventDefault(); started = value; }, { passive: false });
  col.addEventListener("gesturechange", (e) => { if (!canZoom()) return; e.preventDefault(); set(started * e.scale, under(e)); }, { passive: false });

  put();
  return {
    value: () => (canZoom() ? value : 1),
    word,
    set,
    step,
    reset: () => set(1),
    // Ctrl (Cmd) + = - 0, by the key's place. True when it was one of them.
    key(e) {
      if (!canZoom()) return false;
      const direction = e.code === "Equal" || e.code === "NumpadAdd" ? 1 : e.code === "Minus" || e.code === "NumpadSubtract" ? -1
        : e.code === "Digit0" || e.code === "Numpad0" ? 0 : null;
      if (direction === null) return false;
      if (direction) step(direction); else set(1);
      return true;
    },
  };
}
