// 맨 아래로: where a conversation's scroll box lands and whether it follows what is being written (ask.js, and any
// other box of messages). One controller per scroll box, no DOM of its own: the caller draws the pill.
//
// - land(): the box is shown again (a tab, a view, a reload). It goes to the last line, unless a jump to one entry is
//   pending (that wins), or 창 전환 시 맨 아래로 is off and the box was seen before (it goes back to that place).
// - For SETTLE ms after landing or after content grew, every frame checks that the box is still at its last line: late
//   pictures, tables and diagrams, and turns drawn only when they come into view (content-visibility) change the height
//   after the first move, sometimes inside one frame where a ResizeObserver cannot see it.
// - Following: while held, content that grows keeps the box at its last line. The person going up lets go; a wheel,
//   a touch, a press or a key in the box stops the settle at once. Coming back near the last line takes hold again.
// - A move up that only comes from the box getting shorter (the browser clamps scrollTop) is not the person going up.
// - No smooth scrolling here, no focus moves, nothing announced.

export const NEAR = 80;      // px: "at the last line" for the person
export const SETTLE = 1500;  // ms of checks after a landing
const USER_MS = 1000;      // ms after a wheel, touch, press or key that a scroll is the person's
const UP_KEYS = new Set(["ArrowUp", "PageUp", "Home"]);
const ANY_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);

// box: the scroll element. options: enabled() (the setting), visible() (the box is on screen), onHold(on) (the
// caller marks it, e.g. a class that turns scroll anchoring off), mark() / goTo(mark) (a place by content, e.g. an
// entry and the offset into it: a conversation drawn anew does not have the same heights), frame/cancel/now (tests).
const CONTROLLERS = new WeakMap();  // box -> its controller (keyscroll.js tells it about the keys it redirects)

// A key pressed for this box that keyscroll.js scrolls itself (the focus was not in the box, so its keydown never
// came here): the same as the person's own key, the settle stops and going up lets go. False: no such box.
export function userKey(box, key) {
  const controller = CONTROLLERS.get(box);
  if (controller) controller.key(key);
  return !!controller;
}

export function create(box, options = {}) {
  const near = options.near ?? NEAR, settleFor = options.settle ?? SETTLE;
  const enabled = options.enabled || (() => true);
  const visible = options.visible || (() => true);
  const onHold = options.onHold || (() => {});
  const mark = options.mark || (() => null), goTo = options.goTo || (() => false);
  const frame = options.frame || ((f) => requestAnimationFrame(f));
  const cancel = options.cancel || ((id) => cancelAnimationFrame(id));
  const now = options.now || (() => performance.now());
  let held = true, lastTop = 0, lastHeight = 0, until = 0, ticket = null, aim = null, touched = -Infinity;
  const places = new Map();  // key -> {top, gap, mark} when it was left (for the setting off)

  const gap = () => box.scrollHeight - box.scrollTop - box.clientHeight;
  const nearBottom = () => gap() < near;
  const note = () => { lastTop = box.scrollTop; lastHeight = box.scrollHeight; };

  function hold(on) {
    held = on;
    onHold(on);
  }

  function toBottom() {
    box.scrollTop = box.scrollHeight;
    note();  // our own move is not the person going up
  }

  function stop() {
    if (ticket !== null) cancel(ticket);
    ticket = null;
    until = 0;
    aim = null;
  }

  // Back to a kept place: by its content when the caller can, else the same scrollTop.
  function restore(place) {
    if (!(place.mark && goTo(place.mark))) box.scrollTop = place.top;
    note();
  }

  function step() {
    ticket = null;
    if (now() > until || (!held && !aim)) { until = 0; aim = null; return; }
    if (visible()) {
      if (aim) restore(aim);
      else if (gap() > 1) toBottom();
    }
    ticket = frame(step);
  }

  function settle() {
    aim = null;
    until = now() + settleFor;
    if (ticket === null) ticket = frame(step);
  }

  // To the last line and follow from there (also when a question is sent).
  function stick() {
    hold(true);
    toBottom();
    settle();
  }

  // The box is shown again. pending: a jump to one entry waits (the caller does it). key: whose place this is.
  function land({ key = null, pending = false } = {}) {
    if (pending) { stop(); return "pending"; }
    const place = !enabled() && key !== null ? places.get(key) : null;
    if (place && place.gap >= near) {
      stop();
      hold(false);
      restore(place);
      aim = place;  // checked again while late content settles, as the last line is
      until = now() + settleFor;
      ticket = frame(step);
      return "kept";
    }
    stick();
    return "bottom";
  }

  // The box is hidden or shows another conversation: its place is kept for the setting off.
  function leave(key = null) {
    if (key !== null && box.clientHeight > 0) places.set(key, { top: box.scrollTop, gap: gap(), mark: mark() });
    stop();
  }

  // A jump to one entry: it goes there and stays.
  function release() {
    stop();
    hold(false);
  }

  // Content changed size: a held box stays at its last line. True when it moved or was already there.
  function grew() {
    if (!held || aim || !visible()) return false;
    if (gap() > 1) toBottom();
    else note();
    settle();
    return true;
  }

  function scrolled() {
    const top = box.scrollTop, height = box.scrollHeight;
    // Up: the person's hand (a wheel, a touch, a key, the scrollbar) lets go. Without one, only after the settle and
    // while the content did not get shorter (find in page, a screen reader): while it settles the browser itself moves
    // the box (turns laid out as they come into view, a clamp).
    const hand = now() - touched < USER_MS;
    if (top < lastTop - 1 && gap() > 1 && (hand || (ticket === null && height >= lastHeight))) release();
    else if (top > lastTop && nearBottom() && !held) hold(true);
    lastTop = top;
    lastHeight = height;
  }

  // The person's own hand: the settle stops before their scroll happens, and going up lets go at once.
  function intent(e) {
    touched = now();
    stop();
    if ((e.type === "wheel" && e.deltaY < 0) || (e.type === "keydown" && UP_KEYS.has(e.key))) release();
  }

  box.addEventListener("scroll", scrolled, { passive: true });
  for (const name of ["wheel", "touchstart", "pointerdown"]) box.addEventListener(name, intent, { passive: true });
  box.addEventListener("keydown", (e) => {
    const typing = e.target?.closest?.("input, textarea, select, [contenteditable]");  // the caret moves, not the box
    if (ANY_KEYS.has(e.key) && !typing) intent(e);
  });
  onHold(true);

  const controller = {
    key: (key) => intent({ type: "keydown", key }),
    land, leave, stick, release, grew, nearBottom, toBottom,
    held: () => held,
    settling: () => ticket !== null,
    forget: (key) => places.delete(key),
  };
  CONTROLLERS.set(box, controller);
  return controller;
}
