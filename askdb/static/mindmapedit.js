// Editing a mind map by hand (design mindmap §8.1, §12.3): rename, add, delete, move (keys and drag), undo and redo.
// Every change is a pure function of mindmapmodel.js that gives a new tree; this file only asks for it, keeps the
// stack of trees and tells the person what happened (a role="status" line). Saving is the dialog's.
import { h } from "./ui.js";
import * as M from "./mindmapmodel.js";

const SURE_OVER = 5;   // a branch of more nodes than this asks before it is deleted
const HOLD = 400;      // ms: a touch starts a drag after this long
const DRAG = 6;        // px: a mouse starts a drag after this far

// env: {view, tree(), apply(tree, words, select), say(text), ask(text, actions), drawer(id)}
export function createEditor(env, first) {
  const { view } = env;
  let history = new M.History(first), saved = first;
  let box = null;   // {id, wrap, input}: the open rename box
  let layer = null;
  const tree = () => history.now;
  const rootId = () => tree().root.id;
  const labelOf = (id) => M.index(tree()).get(id)?.node.label || "";

  function commit(next, words, select) {
    if (next === tree()) return false;
    history.push(next);
    env.apply(next, words, select);
    return true;
  }

  // --- the rename box, over the node (its place goes in as custom properties of a class) ---
  function closeBox(keep) {
    if (!box) return;
    const { id, wrap, input } = box;
    box = null;
    const text = input.value;
    wrap.remove();
    const next = keep ? M.rename(tree(), id, text) : tree();
    const label = M.index(next).get(id)?.node.label || text;
    if (!commit(next, `이름을 '${label}'(으)로 바꿨습니다`, id)) view.focusNode(id);
  }
  function rename(id, first = null) {
    if (!id || id.endsWith(":more")) return;
    closeBox(true);
    const at = view.boxOf(id);
    if (!at) return;
    if (!layer) { layer = h("div", { class: "mm-edit-layer" }); view.el.append(layer); }
    const input = h("input", { type: "text", class: "input", "aria-label": "가지 이름", maxlength: String(M.MAX_LABEL), autocomplete: "off", "data-key": "mm-rename" });
    input.value = first ?? labelOf(id);
    const wrap = h("div", { class: "mm-rename" }, input);
    wrap.style.setProperty("--mm-x", `${Math.round(at.x)}px`);
    wrap.style.setProperty("--mm-y", `${Math.round(at.y)}px`);
    wrap.style.setProperty("--mm-w", `${Math.max(120, Math.round(at.w))}px`);
    layer.append(wrap);
    box = { id, wrap, input };
    input.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); closeBox(true); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeBox(false); }
    });
    input.addEventListener("blur", () => { if (box && box.input === input) closeBox(true); });
    input.focus();
    if (first === null) input.select();
  }

  // --- adding and deleting ---
  function addChild(id) {
    const nid = M.newId(tree());
    const next = M.addChild(tree(), id, "새 가지", nid);
    if (next === tree()) { env.say("더 추가할 수 없습니다. 단계나 개수의 한도입니다."); return; }
    view.state.open.add(id);
    commit(next, `'${labelOf(id)}' 아래에 새 가지를 더했습니다`, nid);
    rename(nid);
  }
  function addSibling(id) {
    if (id === rootId()) { addChild(id); return; }
    const nid = M.newId(tree());
    const next = M.addSibling(tree(), id, "새 가지", nid);
    if (next === tree()) { env.say("더 추가할 수 없습니다. 개수의 한도입니다."); return; }
    commit(next, "새 가지를 더했습니다", nid);
    rename(nid);
  }
  function remove(id) {
    if (id === rootId()) { env.say("가운데 주제는 지울 수 없습니다."); return; }
    const found = M.index(tree()).get(id);
    if (!found) return;
    const size = M.subtreeSize(found.node), label = found.node.label, up = found.parent.id;
    const run = () => { env.ask(null); commit(M.remove(tree(), id), `'${label}'을 지웠습니다`, up); };
    if (size > SURE_OVER) {
      env.ask(`'${label}'과 하위 ${size - 1}개를 지울까요?`, [{ label: "지우기", danger: true, run }, { label: "취소", run: () => env.ask(null) }]);
    } else run();
  }
  function describe(id, text) {
    commit(M.describe(tree(), id, text), "설명을 고쳤습니다");
  }
  function layoutMode(mode) {
    commit(M.setLayout(tree(), mode), "배치를 바꿨습니다");
  }

  // --- moving ---
  function moveTo(id, parent, at, words) {
    const next = M.move(tree(), id, parent, at);
    if (next === tree()) { env.say("그 자리로는 옮길 수 없습니다"); return false; }
    view.state.open.add(parent);
    return commit(next, words || `'${labelOf(id)}'을 '${labelOf(parent)}' 아래로 옮겼습니다`, id);
  }
  function shift(id, step) {
    const found = M.index(tree()).get(id);
    if (!found?.parent) return;
    const list = found.parent.children, from = list.indexOf(found.node), to = from + step;
    if (to < 0 || to >= list.length) return;
    moveTo(id, found.parent.id, to, `'${found.node.label}'을 ${step < 0 ? "위" : "아래"}로 옮겼습니다`);
  }
  function outOne(id) {
    const found = M.index(tree()).get(id);
    const up = found?.parent && M.index(tree()).get(found.parent.id);
    if (!up?.parent) return;
    moveTo(id, up.parent.id, up.parent.children.indexOf(up.node) + 1);
  }
  function intoAbove(id) {
    const found = M.index(tree()).get(id);
    const list = found?.parent?.children || [], at = list.indexOf(found?.node);
    if (at > 0) moveTo(id, list[at - 1].id, Infinity);
  }

  // --- the keyboard (§12.3); true when the key was used ---
  function key(e) {
    if (e.target.closest?.(".mm-rename")) return true;
    if (e.isComposing || e.keyCode === 229) return false;
    const mod = e.ctrlKey || e.metaKey;
    const id = e.target.closest?.(".mm-node")?.getAttribute("data-id") || view.state.selected || rootId();
    if (mod && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === "z" && !e.shiftKey) { e.preventDefault(); undo(); return true; }
      if ((k === "z" && e.shiftKey) || k === "y") { e.preventDefault(); redo(); return true; }
      if (e.key === "Enter") { e.preventDefault(); env.drawer(id); return true; }
      return false;
    }
    if (id.endsWith(":more")) return false;
    if (e.altKey && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) {
      e.preventDefault();
      if (id === rootId()) return true;
      if (e.key === "ArrowUp") shift(id, -1);
      else if (e.key === "ArrowDown") shift(id, 1);
      else if (e.key === "ArrowLeft") outOne(id);
      else intoAbove(id);
      return true;
    }
    if (e.altKey) return false;
    if (e.key === "F2") { e.preventDefault(); rename(id); return true; }
    if (e.key === "Tab" && !e.shiftKey) { e.preventDefault(); addChild(id); return true; }
    if (e.key === "Enter") { e.preventDefault(); addSibling(id); return true; }
    if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); remove(id); return true; }
    if (e.key.length === 1 && e.key !== " " && !e.target.closest?.("input, textarea")) { e.preventDefault(); rename(id, e.key); return true; }
    return false;
  }

  // --- drag (§12.3): a ghost follows the pointer, the node under it is the target ---
  function nodeDown(e, id) {
    if ((e.button || 0) > 0 || id === rootId() || id.endsWith(":more") || e.target.closest?.(".mm-knob, .mm-plus, .mm-info") || box) return;
    const start = { x: e.clientX, y: e.clientY };
    const own = view.layoutOut().nodes.find((n) => n.id === id);
    let active = false, ghost = null, target = null, timer = null, mark = null;
    const hit = (p) => {
      const n = view.layoutOut().nodes.find((x) => !x.more && x.id !== id && p.x >= x.x && p.x <= x.x + x.w && p.y >= x.y && p.y <= x.y + x.h);
      if (!n) return null;
      const lower = (p.y - n.y) / n.h;
      const zone = n.id === rootId() ? "into" : lower < 0.25 ? "before" : lower > 0.75 ? "after" : "into";
      const legal = !M.pathTo(tree(), n.id).some((x) => x.id === id);
      return { id: n.id, zone, legal };
    };
    const unmark = () => { if (mark) { view.nodeEl(mark)?.classList.remove("mm-drop", "mm-nodrop"); mark = null; } };
    const begin = () => {
      active = true;
      ghost = view.nodeEl(id)?.cloneNode(true);
      if (!ghost) { active = false; return; }
      ghost.setAttribute("class", "mm-node mm-ghost");
      ghost.removeAttribute("data-id");
      ghost.removeAttribute("aria-label");
      ghost.setAttribute("aria-hidden", "true");
      view.svg.append(ghost);
      env.say("옮길 곳의 가지 위에 놓으세요. 위쪽과 아래쪽 가장자리는 순서 바꾸기, 가운데는 하위로 옮기기입니다. Esc로 취소합니다.");
    };
    const move = (ev) => {
      if (!active) {
        if (Math.hypot(ev.clientX - start.x, ev.clientY - start.y) < DRAG) return;
        if (ev.pointerType === "touch") { finish(); return; }   // a touch that moves before the hold is not a drag
        begin();
        if (!active) return;
      }
      const p = view.toSvg(ev.clientX, ev.clientY);
      ghost.setAttribute("transform", `translate(${p.x - own.w / 2} ${p.y - own.h / 2})`);
      target = hit(p);
      unmark();
      if (target) { mark = target.id; view.nodeEl(mark)?.classList.add(target.legal ? "mm-drop" : "mm-nodrop"); }
    };
    function finish() {
      clearTimeout(timer);
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      document.removeEventListener("pointercancel", cancel);
      document.removeEventListener("keydown", esc, true);
      unmark();
      ghost?.remove();
    }
    const swallow = () => {
      const stop = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
      view.svg.addEventListener("click", stop, { capture: true, once: true });
      setTimeout(() => view.svg.removeEventListener("click", stop, { capture: true }), 0);
    };
    function up() {
      const done = active ? target : null;
      const was = active;
      finish();
      if (!was) return;
      swallow();
      if (!done || !done.legal) { env.say(done ? "그 자리로는 옮길 수 없습니다" : "옮기지 않았습니다"); return; }
      if (done.zone === "into") { moveTo(id, done.id, Infinity); return; }
      const found = M.index(tree()).get(done.id), list = found.parent.children;
      let at = list.indexOf(found.node) + (done.zone === "after" ? 1 : 0);
      const from = M.index(tree()).get(id);
      if (from.parent === found.parent && list.indexOf(from.node) < at) at -= 1;
      moveTo(id, found.parent.id, at);
    }
    function cancel() { const was = active; finish(); if (was) { swallow(); env.say("옮기지 않았습니다"); } }
    function esc(ev) { if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); cancel(); } }
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
    document.addEventListener("pointercancel", cancel);
    document.addEventListener("keydown", esc, true);
    if (e.pointerType === "touch") timer = setTimeout(begin, HOLD);
  }

  function undo() {
    if (!history.canUndo) return;
    env.apply(history.undo(), "되돌렸습니다");
  }
  function redo() {
    if (!history.canRedo) return;
    env.apply(history.redo(), "다시 실행했습니다");
  }

  return {
    rename, addChild, addSibling, remove, describe, layout: layoutMode, key, nodeDown, undo, redo,
    canUndo: () => history.canUndo, canRedo: () => history.canRedo,
    dirty: () => history.now !== saved,
    reset(next) { history = new M.History(next); saved = next; },
    leave() { closeBox(false); layer?.remove(); layer = null; },
  };
}
