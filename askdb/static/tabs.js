// The strip of open conversations in #tabstrip (design §1). The state is app.js's (app.tabs); this
// module only draws it: the strip in desktop mode, the `▣ n` button and its sheet in app mode.
// paint() is called whenever the shell is repainted, and every second while a tab is answering.
import { h, icon, fill, openDialog, openMenu, seconds } from "./ui.js";
import { renameDialog, stopChat } from "./ask.js";
import * as bz from "./busy.js";

const WORD = { queued: "대기", answering: "답변 중", done: "새 답", failed: "실패", stopped: "중지됨" };
const STRONGEST = ["failed", "done", "stopped", "answering", "queued"];
const GLYPH = { queued: "queue", done: "tick", failed: "warn", stopped: "stop" };

const made = [];  // every strip made by create(): the module-level paint, reset and appButton go through them
// One strip: `root` is its element, `group` goes into its tab ids (so two strips never share an id), `body` is
// the element its tabs control (default: the one question view). `app` is the app object, or the dock's facade.
export function create(app, { root, group = "g1", body = null } = {}) {
let list, prev, next, add, all, stopAllButton, live;
const spacer = h("span", { class: "tb-fill", "aria-hidden": "true" });  // pushes the list menu to the right edge
let timer = null, drag = null, dragged = false, activeShown = null;
let sheet = null;  // { box, key, close } while the app-mode sheet is open
let button = null;  // the app-mode `▣ n` button, moved from heading to heading
const known = new Map();  // cid -> the state last seen, for the live line

function build() {
  const step = (name, glyph, direction) => h("button", { type: "button", class: "btn quiet iconbtn small tb-scroll",
    "aria-label": name, title: name, hidden: true,
    onclick: () => list.scrollBy({ left: direction * Math.max(120, list.clientWidth * 0.6) }) }, icon(glyph));
  prev = step("탭 목록 왼쪽으로", "left", -1);
  next = step("탭 목록 오른쪽으로", "right", 1);
  list = h("div", { class: "tb-list", role: "tablist", "aria-label": "열린 대화" });
  add = h("button", { type: "button", class: "btn quiet iconbtn small", "aria-label": "새 대화 탭", title: "새 대화 탭",
    "data-key": "tab-add", onclick: () => app.newChat(null) }, icon("plus"));
  all = h("button", { type: "button", class: "btn quiet iconbtn small", "aria-label": "열린 탭 모두 보기",
    title: "열린 탭 모두 보기", "aria-haspopup": "menu", "data-key": "tab-all", onclick: () => allMenu() },
  icon("chev-down"));
  stopAllButton = h("button", { type: "button", class: "btn quiet small tb-stop-all", "data-key": "tab-stop-all",
    "aria-label": "모든 질문 중지", title: "이 프로젝트에서 답하는 중이거나 기다리는 질문을 모두 중지", hidden: true,
    onclick: () => app.stopAll() }, icon("stop"), "모두 중지");
  live = h("p", { class: "sr", "aria-live": "polite" });
  wire();
}

function reset() {
  clearInterval(timer);
  timer = drag = activeShown = null;
  sheet?.close();
  known.clear();
  list.replaceChildren();
  live.textContent = "";
  root.replaceChildren();
  unlabelPanel();
}

// --- states -------------------------------------------------------------------------------------

const clock = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

function estimateWords(estimate) {
  if (!estimate?.n) return "예상 시간 기록 없음";
  if (estimate.n < 3) return `지난번 ${seconds(Math.round(estimate.last))}`;
  return `보통 ${seconds(Math.round(estimate.median))}`;
}

// The words of design §1.2 for one tab: [text in the tab, label].
function words({ state, title, ahead, elapsed, estimate }) {
  if (state === "queued") return [`대기 ${ahead + 1}`, `${title} · 대기 중, 앞에 ${ahead}개`];
  if (state === "answering") {
    return [clock(elapsed), `${title} · 답변 중 · 경과 ${seconds(elapsed)} · ${estimateWords(estimate)}`];
  }
  if (state === "done") return ["새 답", `${title} · 새 답이 도착했습니다`];
  if (state === "failed") return ["실패", `${title} · 답변에 실패했습니다`];
  if (state === "stopped") return ["중지됨", `${title} · 답변을 중지했습니다`];
  return ["", `${title} · 진행 중인 질문 없음`];
}

// Shape differs for every state, so colour is never the only sign.
function glyph(state) {
  if (state === "answering") return bz.glyph({ state: "running" });  // busy.js: the same ring as in the trees
  if (state === "done") return bz.glyph({ state: "waiting" });
  if (state === "stopped") return icon("stop", "tb-sq");
  return icon(GLYPH[state] || "ring");
}

function paintGlyph(box, state) {
  if (box.dataset.state === state) return;  // a running spinner is not restarted
  box.dataset.state = state;
  fill(box, glyph(state));
}

const activeCid = () => app.tabs.active?.() ?? app.state.cid;
const showing = () => app.state.view === "ask";

// One polite line when a tab that is not in front gets its answer or fails.
function announce(states) {
  if (!app.state.chats) return;
  for (const [cid, found] of states) {
    const before = known.get(cid);
    known.set(cid, found.state);
    if (before === undefined || before === found.state || (showing() && cid === activeCid())) continue;
    if (found.state === "done") live.replaceChildren(`‘${found.title}’ 답변이 도착했습니다`);
    else if (found.state === "failed") live.replaceChildren(`‘${found.title}’ 답변이 실패했습니다`);
  }
  for (const cid of known.keys()) if (!states.has(cid)) known.delete(cid);
}

// --- painting -----------------------------------------------------------------------------------

function paint() {
  const cids = app.state.id ? app.tabs.list() : [];
  const states = new Map(cids.map((cid) => [cid, app.tabs.stateOf(cid)]));
  announce(states);
  const phone = app.state.mode === "app";
  paintButton(states);
  stopAllButton.hidden = (app.state.chats?.running.length || 0) < 2;
  if (sheet) {
    if (phone && cids.length) paintSheet(states);
    else sheet.close();
  }

  if (!cids.length) root.replaceChildren();
  else if (phone) {
    if (root.firstChild !== live || root.childElementCount !== 1) root.replaceChildren(live);
    unlabelPanel();
  } else {
    if (list.parentNode !== root) root.replaceChildren(prev, list, next, add, spacer, stopAllButton, all, live);
    if (app.tabs.menu && app.tabs.menu.parentNode !== root) root.append(app.tabs.menu);
    paintStrip(states);
  }
  if (!cids.length) unlabelPanel();
  root.classList.toggle("tb-strip", !phone && cids.length > 0);

  const ticking = [...states.values()].some((s) => s.state === "answering");
  if (ticking && !timer) timer = setInterval(paint, 1000);
  else if (!ticking && timer) {
    clearInterval(timer);
    timer = null;
  }
}

const tabs = () => [...list.children];
const tabOf = (cid) => tabs().find((tab) => tab.dataset.cid === cid);

function makeTab(cid) {
  return h("button", { type: "button", class: "tb", role: "tab", id: `tab-${group}-${cid}`, "aria-controls": body?.id || "v-ask", tabindex: "-1",
    "data-cid": cid, "data-kind": "chat", "data-key": `tab-${cid}` },
  icon("chat", "tb-kind kind-ico"),
  h("span", { class: "tb-glyph", "aria-hidden": "true" }),
  h("span", { class: "tb-title" }),
  h("span", { class: "tb-text" }),
  h("span", { class: "tb-stop", role: "button", "aria-label": "중지", title: "중지", hidden: true }, icon("stop")),
  h("span", { class: "tb-close", "aria-hidden": "true", title: "닫기" }, icon("x")),
  h("progress", { class: "tb-bar", max: "100", value: "0", "aria-hidden": "true", hidden: true }));
}

// The tooltip: the words of the tab and the folders the conversation is in.
function folderLine(cid, label) {
  const nodes = app.state.chats?.nodes || [];
  const path = [];
  for (let id = nodes.find((n) => n.id === cid)?.parent; id && path.length < 8;) {
    const folder = nodes.find((n) => n.id === id);
    if (!folder) break;
    path.unshift(folder.title);
    id = folder.parent;
  }
  return path.length ? `${label}\n폴더: ${path.join(" › ")}` : label;
}

// A conversation about a note (note chat) wears the note's icon and says so.
const isNote = (cid) => !!app.state.chats?.nodes?.find((n) => n.id === cid)?.note;

function paintTab(tab, found, active) {
  const [text, label] = words(found);
  const noted = isNote(tab.dataset.cid);
  tab.querySelector(".tb-kind use")?.setAttribute("href", `#i-${noted ? "doc" : "chat"}`);
  const set = (element, value) => { if (element.textContent !== value) element.textContent = value; };
  const attribute = (name, value) => { if (tab.getAttribute(name) !== value) tab.setAttribute(name, value); };
  paintGlyph(tab.querySelector(".tb-glyph"), found.state);
  set(tab.querySelector(".tb-title"), found.title);
  set(tab.querySelector(".tb-text"), text);
  attribute("aria-label", noted ? `노트 대화 ${label}` : `대화 ${label}`);  // the kind is said, not only coloured (treekinds.css)
  attribute("title", folderLine(tab.dataset.cid, `대화 · ${label}`));
  attribute("aria-selected", String(active));
  attribute("data-state", found.state);
  tab.querySelector(".tb-stop").hidden = found.state !== "answering" && found.state !== "queued";
  const bar = tab.querySelector(".tb-bar");
  const { estimate, elapsed } = found;
  const measured = found.state === "answering" && estimate?.n >= 3 && estimate.p80 > 0;
  bar.hidden = found.state !== "answering";
  // Unknown expected time: the bar has no value and runs back and forth.
  if (measured) { const share = Math.round((elapsed / estimate.p80) * 100); if (Number.isFinite(share)) bar.value = Math.max(0, Math.min(100, share)); }
  else bar.removeAttribute("value");
  bar.classList.toggle("over", measured && elapsed > estimate.p80);
}

function paintStrip(states) {
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const at = focused ? tabs().indexOf(focused) : -1;
  const old = new Map(tabs().map((tab) => [tab.dataset.cid, tab]));
  const wanted = [...states].map(([cid, found]) => {
    const tab = old.get(cid) || makeTab(cid);
    paintTab(tab, found, cid === activeCid());
    return tab;
  });
  for (const tab of tabs()) if (!states.has(tab.dataset.cid)) tab.remove();
  wanted.forEach((tab, i) => { if (list.children[i] !== tab) list.insertBefore(tab, list.children[i] || null); });

  // Closed or moved under the keyboard: the same tab if it is still there, else its neighbour.
  if (focused && document.activeElement !== focused) {
    (focused.isConnected ? focused : wanted[Math.min(at, wanted.length - 1)])?.focus({ preventScroll: true });
  }
  rove();
  labelPanel();
  arrows();  // first: the ◀ ▶ buttons take room from the strip
  if (activeShown !== activeCid() && reveal()) activeShown = activeCid();
}

// The conversation under the strip is the tab's panel, named by the tab in front.
function labelPanel() {
  const panel = body || document.getElementById("v-ask"), front = tabOf(activeCid());
  panel.setAttribute("role", "tabpanel");
  if (front) panel.setAttribute("aria-labelledby", front.id);
  else panel.removeAttribute("aria-labelledby");
}

function unlabelPanel() {
  const panel = body || document.getElementById("v-ask");
  panel.removeAttribute("role");
  panel.removeAttribute("aria-labelledby");
}

// One tab is in the tab order: the focused one, else the active one.
function rove() {
  const found = tabs();
  const stop = found.find((tab) => tab === document.activeElement) || tabOf(activeCid()) || found[0];
  for (const tab of found) tab.tabIndex = tab === stop ? 0 : -1;
}

// Scrolls the strip (and nothing else) until the tab is whole. False while the strip is not shown.
function reveal(tab = tabOf(activeCid())) {
  if (!tab || !list.clientWidth) return false;
  const box = list.getBoundingClientRect(), rect = tab.getBoundingClientRect();
  if (rect.left < box.left) list.scrollLeft -= box.left - rect.left;
  else if (rect.right > box.right) list.scrollLeft += rect.right - box.right;
  return true;
}

// Where the strip comes to rest, no tab is cut at the left edge (under the ◀): the one that is goes out of sight, or
// comes whole, whichever keeps the tab in front visible.
let settling = null;
function settle() {
  if (drag?.on || !list.clientWidth) return;
  const box = list.getBoundingClientRect();
  const cut = tabs().find((tab) => { const r = tab.getBoundingClientRect(); return r.left < box.left - 1 && r.right > box.left + 1; });
  if (!cut) return;
  const rect = cut.getBoundingClientRect();
  const front = tabOf(activeCid())?.getBoundingClientRect();
  const forward = rect.right - box.left, back = box.left - rect.left;
  const max = list.scrollWidth - list.clientWidth;
  if (list.scrollLeft + forward <= max && (!front || front.left - forward >= box.left)) list.scrollLeft += forward;
  else if (!front || front.right + back <= box.right) list.scrollLeft -= back;
}

// ◀ ▶ show while the tabs do not fit; the one at its end is off.
function arrows() {
  if (!list.clientWidth) return;
  const wide = list.scrollWidth - list.clientWidth > (prev.hidden ? 1 : prev.offsetWidth + next.offsetWidth + 1);
  prev.hidden = next.hidden = !wide;
  prev.disabled = list.scrollLeft <= 0;
  next.disabled = list.scrollLeft + list.clientWidth >= list.scrollWidth - 1;
  // A tab that goes on beyond an edge fades out there, instead of being cut off hard.
  list.classList.toggle("fade-l", wide && !prev.disabled);
  list.classList.toggle("fade-r", wide && !next.disabled);
}

// --- actions ------------------------------------------------------------------------------------

const activate = (cid) => { if (!showing() || cid !== activeCid()) app.tabs.open(cid); };

// The one in front goes last, so that closing the others does not move the window on the way.
function closeAll(cids) {
  const order = [...cids].sort((a, b) => (a === activeCid()) - (b === activeCid()));
  for (const cid of order) app.tabs.close(cid);
}

const nodeOf = (cid) => app.state.chats?.nodes.find((n) => n.id === cid);

function tabMenu(tab, at) {
  const cid = tab.dataset.cid;
  const cids = app.tabs.list();
  const right = cids.slice(cids.indexOf(cid) + 1);
  const node = nodeOf(cid);
  openMenu(tab, [
    ["answering", "queued"].includes(app.tabs.stateOf(cid).state)
      && { label: "중지", icon: "stop", onSelect: () => stopChat(cid) },
    ...(app.tabs.items?.(cid) || []),
    { label: "닫기", icon: "x", hint: "Del", onSelect: () => app.tabs.close(cid) },
    { label: "다른 탭 닫기", disabled: cids.length < 2, onSelect: () => closeAll(cids.filter((id) => id !== cid)) },
    { label: "오른쪽 탭 닫기", disabled: !right.length, onSelect: () => closeAll(right) },
    "sep",
    { label: "새 창에서 열기", icon: "window", disabled: !node, onSelect: () => app.openWindow(cid) },
    { label: "이름 바꾸기", icon: "edit", disabled: !node, onSelect: () => renameDialog(node) },
  ], { at });
}

function allMenu() {
  const cids = app.tabs.list();
  openMenu(all, [
    ...cids.map((cid) => {
      const found = app.tabs.stateOf(cid);
      const hint = [found.state === "queued" ? `대기 ${found.ahead + 1}` : WORD[found.state],
        cid === activeCid() && "지금 보는 탭"].filter(Boolean).join(" · ");
      return { label: found.title, icon: found.state === "answering" ? "clock" : GLYPH[found.state] || "ring",
        hint: hint || null, onSelect: () => activate(cid) };
    }),
    "sep",
    { label: "다른 탭 모두 닫기", disabled: cids.length < 2,
      onSelect: () => closeAll(cids.filter((cid) => cid !== activeCid())) },
  ]);
}

// --- keyboard and pointer -----------------------------------------------------------------------

function onKey(e) {
  const tab = e.target.closest(".tb");
  if (!tab) return;
  const found = tabs(), i = found.indexOf(tab), cid = tab.dataset.cid;
  const focus = (target) => {
    if (!target) return;
    target.focus({ preventScroll: true });
    reveal(target);
    rove();
  };
  // Alt+←/→ (and Alt+Shift+←/→) move the tab; a polite line says where it went.
  if (e.altKey && !e.ctrlKey && !e.metaKey && (e.code === "ArrowLeft" || e.code === "ArrowRight")) {
    const to = i + (e.code === "ArrowLeft" ? -1 : 1);
    if (to >= 0 && to < found.length) {
      app.tabs.move(cid, to);
      reveal(tabOf(cid));
      live.replaceChildren(`${to + 1}번째로 옮겼습니다`);
    }
  } else if (e.ctrlKey || e.altKey) return;
  else if (e.key === "Delete" || (e.key === "Backspace" && e.metaKey)) app.tabs.close(cid);
  else if (e.metaKey) return;
  else if (e.key === "ArrowLeft") focus(found[(i - 1 + found.length) % found.length]);
  else if (e.key === "ArrowRight") focus(found[(i + 1) % found.length]);
  else if (e.key === "Home") focus(found[0]);
  else if (e.key === "End") focus(found[found.length - 1]);
  else if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) {
    const box = tab.getBoundingClientRect();
    tabMenu(tab, { x: box.left, y: box.bottom });
  } else return;  // Enter and Space click the button: manual activation
  e.preventDefault();
}

const unmark = () => { for (const tab of tabs()) tab.classList.remove("tb-before", "tb-after", "tb-dragged"); };

// Where the dragged tab would land: its index among the others, marked on the tab at that place.
function aim(x) {
  const others = tabs().filter((tab) => tab.dataset.cid !== drag.cid);
  const index = others.filter((tab) => {
    const box = tab.getBoundingClientRect();
    return box.left + box.width / 2 < x;
  }).length;
  unmark();
  tabOf(drag.cid)?.classList.add("tb-dragged");
  if (index < others.length) others[index].classList.add("tb-before");
  else others[others.length - 1]?.classList.add("tb-after");
  drag.index = index;
}

function endDrag(drop) {
  const found = drag;
  drag = null;
  if (!found?.on) return;
  unmark();
  dragged = true;  // the click that may follow is not an activation
  setTimeout(() => { dragged = false; }, 0);
  app.tabs.endPreview?.();
  if (drop && found.target) app.tabs.drop(found.cid, found.target);
  else if (drop && found.index !== null) app.tabs.move(found.cid, found.index);
}

function wire() {
  list.addEventListener("keydown", onKey);
  list.addEventListener("focusin", rove);
  list.addEventListener("click", (e) => {
    const tab = e.target.closest(".tb");
    if (!tab || dragged) return;
    if (e.target.closest(".tb-stop")) stopChat(tab.dataset.cid);  // without leaving the tab in front
    else if (e.target.closest(".tb-close")) app.tabs.close(tab.dataset.cid);
    else activate(tab.dataset.cid);
  });
  list.addEventListener("mousedown", (e) => { if (e.button === 1) e.preventDefault(); });  // no autoscroll
  list.addEventListener("auxclick", (e) => {
    const tab = e.target.closest(".tb");
    if (!tab || e.button !== 1) return;
    e.preventDefault();
    app.tabs.close(tab.dataset.cid);
  });
  list.addEventListener("contextmenu", (e) => {
    const tab = e.target.closest(".tb");
    if (!tab) return;
    e.preventDefault();
    const box = tab.getBoundingClientRect();
    tabMenu(tab, e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : { x: box.left, y: box.bottom });
  });
  // Pointer events, not HTML5 drag and drop. A finger scrolls the strip instead.
  list.addEventListener("pointerdown", (e) => {
    const tab = e.target.closest(".tb");
    if (!tab || e.button !== 0 || e.pointerType === "touch" || e.target.closest(".tb-close, .tb-stop")) return;
    drag = { cid: tab.dataset.cid, id: e.pointerId, x: e.clientX, y: e.clientY, on: false, index: null };
  });
  list.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (!drag.on) {
      if (Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 6) return;
      if (!(e.buttons & 1)) { drag = null; return; }  // released outside before it began
      drag.on = true;
      list.setPointerCapture(e.pointerId);
    }
    const box = list.getBoundingClientRect();
    if (e.clientY < box.top || e.clientY >= box.bottom || e.clientX < box.left || e.clientX > box.right) {
      drag.target = app.tabs.preview?.(e.clientX, e.clientY);
      drag.index = null;
      unmark();
      return;
    }
    drag.target = null;
    app.tabs.endPreview?.();
    if (e.clientX < box.left + 24) list.scrollLeft -= 16;
    else if (e.clientX > box.right - 24) list.scrollLeft += 16;
    aim(e.clientX);
  });
  list.addEventListener("pointerup", () => endDrag(true));
  list.addEventListener("pointercancel", () => endDrag(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && drag?.on) endDrag(false); });
  list.addEventListener("scroll", () => { arrows(); clearTimeout(settling); settling = setTimeout(settle, 140); });
  list.addEventListener("wheel", (e) => {
    if (Math.abs(e.deltaY) <= Math.abs(e.deltaX) || list.scrollWidth <= list.clientWidth) return;
    e.preventDefault();
    list.scrollLeft += e.deltaY;
  }, { passive: false });
  // Also when the view comes back: a hidden strip could not be measured.
  new ResizeObserver(() => {
    if (!list.clientWidth) return;
    arrows();
    reveal();
    activeShown = activeCid();
  }).observe(list);
}

// --- app mode -----------------------------------------------------------------------------------

function appButton() {
  if (!button) {
    button = h("button", { type: "button", class: "btn tb-count", "data-key": "open-tabs",
      "aria-haspopup": "dialog", onclick: openSheet },
    icon("tab"), h("span", { class: "tb-n" }), h("span", { class: "tb-glyph", "aria-hidden": "true" }));
  }
  paintButton(new Map(app.tabs.list().map((cid) => [cid, app.tabs.stateOf(cid)])));
  return button;
}

function paintButton(states) {
  if (!button) return;
  const others = [...states].filter(([cid]) => cid !== activeCid()).map(([, found]) => found.state);
  const strongest = STRONGEST.find((state) => others.includes(state)) || "";
  button.querySelector(".tb-n").textContent = String(states.size);
  const box = button.querySelector(".tb-glyph");
  box.hidden = !strongest;
  paintGlyph(box, strongest || "idle");
  const label = [`${states.size} 열린 대화`, strongest && `다른 대화에 ${WORD[strongest]}`].filter(Boolean).join(", ");
  button.setAttribute("aria-label", label);
  button.title = label;
}

function openSheet() {
  const box = h("div", { class: "tb-sheet" });
  const dialog = openDialog({ title: "열린 대화", body: box, onClose: () => { sheet = null; } });
  sheet = { box, key: "", close: () => { sheet = null; dialog.close(); } };
  paint();
}

function paintSheet(states) {
  const rows = [...states].map(([cid, found]) => [cid, found, words(found)]);
  const running = app.state.chats?.running.length || 0;
  const key = JSON.stringify([activeCid(), running > 1, rows.map(([cid, found, [text]]) => [cid, found.title, found.state, text])]);
  if (key === sheet.key) return;
  sheet.key = key;
  const had = sheet.box.contains(document.activeElement);
  fill(sheet.box, rows.map(([cid, found, [text, label]]) => {
    const mark = h("span", { class: "tb-glyph", "aria-hidden": "true" });
    paintGlyph(mark, found.state);
    return h("div", { class: cid === activeCid() ? "tb-row active" : "tb-row", "data-state": found.state, "data-kind": "chat" },
      h("button", { type: "button", class: "tb-pick", "data-key": `sheet-${cid}`, "aria-label": isNote(cid) ? `노트 대화 ${label}` : `대화 ${label}`,
        "aria-current": cid === activeCid() ? "true" : null,
        onclick: () => { sheet?.close(); activate(cid); } },
      icon(isNote(cid) ? "doc" : "chat", "tb-kind kind-ico"), mark, h("span", { class: "tb-title" }, found.title), h("span", { class: "tb-text" }, text)),
      found.state === "answering" || found.state === "queued"
        ? h("button", { type: "button", class: "btn small tb-row-stop", "data-key": `sheet-stop-${cid}`,
          "aria-label": `${found.title} 답변 중지`, onclick: () => stopChat(cid) }, icon("stop"), "중지")
        : h("button", { type: "button", class: "btn quiet iconbtn", "data-key": `sheet-x-${cid}`,
          "aria-label": `${found.title} 탭 닫기`, onclick: () => app.tabs.close(cid) }, icon("x")));
  }),
  running > 1 && h("button", { type: "button", class: "btn danger tb-new", "data-key": "sheet-stop-all",
    onclick: () => app.stopAll() }, icon("stop"), "모두 중지"),
  h("button", { type: "button", class: "btn tb-new", "data-key": "sheet-new",
    onclick: () => { sheet?.close(); app.newChat(null); } }, icon("plus"), "새 대화"));
  if (had && !sheet.box.contains(document.activeElement)) sheet.box.querySelector("button")?.focus();
}

build();
const self = { paint, reset, appButton, root, group, front: () => app.front?.() !== false };
made.push(self);
return self;
}

// The strip of the one question view (app.js calls these); with several strips, paint and reset reach all of them
// and the app-mode button is the one of the front strip.
const any = () => made.find((strip) => strip.front()) || made[0];
export function init(given) { return create(given, { root: document.getElementById("tabstrip") }); }
export function paint() { made.forEach((strip) => strip.paint()); }
export function reset() { made.forEach((strip) => strip.reset()); }
export function appButton() { return any().appButton(); }
