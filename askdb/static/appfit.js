// A running app's frame sized to what it shows (design chat web app, fit). The page's boot script
// (htmlapp.FIT) measures its own document and posts {askdbApp: 1, kind: "fit", id, height, width, ...}
// to askdb. Those messages are believed only from the frame's own window, from an opaque origin, with
// the random id askdb gave that one frame, and only as sizes: clamped, rate-limited, never markup.
// Sizes go on the box and the frame as CSS custom properties through the CSSOM (no style attribute).

export const FIT_MIN = 120;  // px: the smallest frame
export const FIT_MAX = 720;  // px: the tallest frame; a taller page scrolls inside it
export const FIT_SHARE = 0.8;  // and never more than this share of the chat's height
export const FIT_START = 240;  // px: the skeleton before the first measure
export const FIT_FILL = 480;  // px: a page that grows with its frame (100vh) gets this, not more
export const FIT_ABSURD = 100000;  // px: a size above this is not a size
export const FIT_SHRINK = 2;  // content up to this many times wider than the frame is shrunk to fit
export const FIT_BURST = 30;  // size messages believed per FIT_WINDOW ms; more are dropped
export const FIT_WINDOW = 1000;
export const FIT_WAIT = 1500;  // ms: the skeleton goes even if the page never reports
const WHEEL_SENT = 400;  // px: the most htmlapp.FIT sends; more is not its message
export const WHEEL_BURST = 40;  // wheel hand-offs believed per FIT_WINDOW ms
export const WHEEL_MAX = 120;  // px a single hand-off may scroll the chat (a larger one is cut to this)
export const WHEEL_RATE = 1200;  // px all hand-offs together may scroll the chat per FIT_WINDOW ms
const ID = /^[A-Za-z0-9]{16,64}$/;

// A fresh id for one frame (24 hex digits: htmlapp.FIT_ID accepts 16 to 64 letters and digits).
export function fitId() {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

// The page's one message listener: the handler of the frame whose window sent it, and only from an
// opaque origin. A message from any other window reaches no card. True when a frame matched.
export function routeMessage(e, frames) {
  if (!e || !e.source) return false;
  for (const [frame, heard] of frames) {
    if (e.source === frame.contentWindow) {
      if (e.origin === "null") heard(e.data);
      return true;
    }
  }
  return false;
}

const size = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= FIT_ABSURD;

// The size messages of one frame: a function of a message's data that gives {height, width, fill, own,
// dark} or null for anything else (another id, a size that is no size, one message too many).
export function fitReader(id, now = () => Date.now()) {
  const ok = typeof id === "string" && ID.test(id);
  let since = -Infinity, count = 0;
  return (data) => {
    if (!ok || !data || typeof data !== "object" || data.askdbApp !== 1 || data.kind !== "fit") return null;
    if (data.id !== id || !size(data.height) || !size(data.width)) return null;
    const t = now();
    if (!(t - since < FIT_WINDOW)) { since = t; count = 0; }
    if (++count > FIT_BURST) return null;
    return { height: Math.ceil(data.height), width: Math.ceil(data.width), fill: data.fill === true,
      own: data.own === true, dark: data.dark === true };
  };
}

// The wheel a page could not use at its own end (htmlapp.FIT `kind: "wheel"`): {dy} or null. The chat
// scrolls by it, so a frame never traps the reader's scrolling.
export function wheelReader(id, now = () => Date.now()) {
  const ok = typeof id === "string" && ID.test(id);
  let since = -Infinity, count = 0, moved = 0;
  return (data) => {
    if (!ok || !data || typeof data !== "object" || data.askdbApp !== 1 || data.kind !== "wheel" || data.id !== id) return null;
    const dy = data.dy;
    if (typeof dy !== "number" || !Number.isFinite(dy) || dy === 0 || Math.abs(dy) > WHEEL_SENT) return null;
    const t = now();
    if (!(t - since < FIT_WINDOW)) { since = t; count = 0; moved = 0; }
    if (++count > WHEEL_BURST) return null;
    const step = Math.sign(dy) * Math.min(Math.abs(dy), WHEEL_MAX, WHEEL_RATE - moved);
    if (!step) return null;
    moved += Math.abs(step);
    return { dy: step };
  };
}

// The element that scrolls the chat around `node`: its nearest scrolling ancestor, else the page.
export function scrollerOf(node) {
  for (let el = node?.parentElement; el; el = el.parentElement) {
    const y = getComputedStyle(el).overflowY;
    if ((y === "auto" || y === "scroll") && el.scrollHeight > el.clientHeight + 1) return el;
  }
  return document.scrollingElement || document.documentElement;
}

// The tallest a frame may be in a chat `viewport` px tall.
export function fitLimit(viewport) {
  const share = Number.isFinite(viewport) && viewport > 0 ? Math.floor(viewport * FIT_SHARE) : FIT_MAX;
  return Math.max(FIT_MIN, Math.min(FIT_MAX, share));
}

export function clampHeight(height, limit = FIT_MAX) {
  if (!Number.isFinite(height)) return FIT_MIN;
  return Math.min(Math.max(Math.ceil(height), FIT_MIN), Math.max(FIT_MIN, limit));
}

// How content `content` px wide sits in a frame `box` px wide: "fit", "shrink" (up to FIT_SHRINK times
// wider: shrunk when the person lets it) or "scroll" (wider still: scrolled sideways inside the frame).
export function overflow(content, box) {
  if (!(box > 0) || content <= box + 1) return "fit";
  return content <= box * FIT_SHRINK ? "shrink" : "scroll";
}

const setPx = (el, name, value) => el.style.setProperty(name, `${Math.round(value * 100) / 100}px`);

// Fits `frame` (an iframe in `box`) to the reports of its page. Returns {heard(data) -> bool, auto(on),
// shrink(on), refit(), stop()}. A page's unused wheel scrolls the chat (`options.scroller(box)` finds it). `onState({over, scaled, auto, shrink, fill, height})` follows each change.
export function fitFrame(box, frame, options = {}) {
  const { id, start = FIT_START, onState = () => {}, now } = options;
  // The chat's height: the box that scrolls it (the page when nothing else does).
  const viewport = options.viewport || (() => scrollerOf(box).clientHeight || innerHeight);
  const read = fitReader(id, now), wheel = wheelReader(id, now);
  let auto = options.auto !== false, shrink = options.shrink !== false;
  let report = null, wide = 0, looped = false, fill = false, raf = 0, height = clampHeight(start), stopped = false, said = "";
  box.classList.add("fit", "fit-wait");
  box.classList.toggle("fit-fixed", !auto);
  setPx(box, "--fit-h", height);
  const wait = setTimeout(() => box.classList.remove("fit-wait"), FIT_WAIT);
  const watcher = typeof ResizeObserver === "function" ? new ResizeObserver(() => schedule()) : null;
  watcher?.observe(box);

  function schedule() {
    if (!raf && !stopped) raf = requestAnimationFrame(apply);
  }

  function apply() {
    raf = 0;
    if (stopped || !box.isConnected) return;
    const boxW = box.clientWidth;
    if (!boxW) return;
    // A shrunk page whose frame has since grown (or narrowed past the limit) is measured afresh.
    if (wide && (!shrink || wide <= boxW + 1 || wide > boxW * FIT_SHRINK)) wide = 0;
    const scale = wide ? boxW / wide : 1;
    const free = !!box.closest(".app-big, :fullscreen");  // the big window and full screen size the box
    if (!free) {
      if (auto && report) height = clampHeight(fill ? FIT_FILL : report.height * scale, fitLimit(viewport()));
      else if (!auto) height = box.clientHeight || height;
      if (auto) setPx(box, "--fit-h", height);
    }
    const pad = auto && !free ? 0 : parseFloat(getComputedStyle(box).paddingBottom) || 0;
    const inner = Math.max(FIT_MIN, (free || !auto ? box.clientHeight - pad : height) / scale);
    setPx(frame, "--fit-ih", inner);
    if (wide) {
      setPx(frame, "--fit-w", wide);
      frame.style.setProperty("--fit-s", String(Math.round(scale * 10000) / 10000));
    } else {
      frame.style.removeProperty("--fit-w");
      frame.style.removeProperty("--fit-s");
    }
    box.classList.toggle("fit-own", !!report?.own);
    box.classList.toggle("fit-dark", !!report?.dark);
    box.classList.toggle("fit-scaled", !!wide);
    const state = { over: report ? (wide ? "shrink" : overflow(report.width, boxW)) : "fit", scaled: !!wide,
      auto, shrink, fill, height: Math.round(height) };
    const words = JSON.stringify(state);
    if (words !== said) { said = words; onState(state); }  // only a change
  }

  return {
    // True when `data` was a size message of this frame (believed or dropped): nothing else reads it.
    heard(data) {
      if (data && typeof data === "object" && data.kind === "wheel") {
        const got = wheel(data);
        if (got && !stopped && box.isConnected) (options.scroller || scrollerOf)(box).scrollBy({ top: got.dy });
        return true;
      }
      if (!data || typeof data !== "object" || data.kind !== "fit") return false;
      const got = read(data);
      if (!got || stopped) return true;
      const boxW = box.clientWidth;
      if (wide && got.width > wide + 1) { looped = true; wide = 0; }  // its width follows the frame's: scroll instead
      else if (!wide && !looped && shrink && overflow(got.width, boxW) === "shrink") wide = got.width;
      fill = fill || got.fill;
      report = got;
      if (box.classList.contains("fit-wait")) {
        clearTimeout(wait);
        apply();  // the first measure: at once, without the animation
        requestAnimationFrame(() => box.classList.remove("fit-wait"));
      } else schedule();
      return true;
    },
    auto(on) {
      auto = !!on;
      box.classList.toggle("fit-fixed", !auto);
      if (auto) box.style.removeProperty("height");  // what the person dragged in the fixed mode
      schedule();
    },
    shrink(on) {
      shrink = !!on;
      looped = false;
      if (shrink && report && !wide && overflow(report.width, box.clientWidth) === "shrink") wide = report.width;
      schedule();
    },
    refit: schedule,
    stop() {
      stopped = true;
      clearTimeout(wait);
      if (raf) cancelAnimationFrame(raf);
      watcher?.disconnect();
      box.classList.remove("fit", "fit-wait", "fit-fixed", "fit-own", "fit-dark", "fit-scaled");
      box.style.removeProperty("height");
      box.style.removeProperty("--fit-h");
    },
  };
}
