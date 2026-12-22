// Pictures on a wiki page (design wiki image edit `1, `2): finding a drawn picture in the text, the selected
// picture's frame, width handle and card. Size, alternative text and removal change the page's text only; the file is
// touched by the picture editor alone (wikipaint.js). Every change goes through the editor's history.
import { h, btn, toast, openDialog } from "./ui.js";
import { assetName, MIN_WIDTH, MAX_WIDTH } from "./wikiview.js";
import { offsetOfLine, lineEnd } from "./wikiedit.js";
import * as tables from "./wikitable.js";
import { openEditor } from "./wikipaint.js";

// what the drawn page shows for an image of the text, one each: the count is what `locate` goes by
const PICTURES = "img.wk-img, span.md-img, .wk-html";
const NOT_HERE = "이 그림은 여기서 고칠 수 없습니다. 마크다운에서 고치세요.";
const NO_ALT = "대체 글이 없으면 화면 낭독기가 그림을 설명하지 못합니다.";
const PRESETS = [["작게", 240], ["보통", 480], ["크게", 720]];

const EDGES = { e: "오른쪽", w: "왼쪽", n: "위", s: "아래", nw: "왼쪽 위", ne: "오른쪽 위", sw: "왼쪽 아래", se: "오른쪽 아래" };

// The note stores one width. Project a corner movement on the diagonal to preserve the aspect ratio.
export function dragWidth(edge, w, height, dx, dy) {
  const x = edge.includes("e") ? 1 : edge.includes("w") ? -1 : 0;
  const y = edge.includes("s") ? 1 : edge.includes("n") ? -1 : 0;
  const slope = y * height / Math.max(w, 1);
  const delta = (x * dx + slope * dy) / (x * x + slope * slope || 1);
  return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, Math.round(w + delta)));
}

// Only the local asset already resolved by the wiki renderer can be opened here.
export function originalPicture(node) {
  if (!node?.matches("img.wk-img") || !node.naturalWidth) return;
  const copy = node.cloneNode(false);
  copy.removeAttribute("width");
  copy.removeAttribute("height");
  copy.removeAttribute("tabindex");
  copy.removeAttribute("role");
  copy.className = "wk-fullpic";
  copy.loading = "eager";
  const toggle = btn("창에 맞추기", () => {
    const fit = copy.classList.toggle("fit");
    toggle.textContent = fit ? "원본 크기" : "창에 맞추기";
  }, { attrs: { "data-key": "wk-img-fit" } });
  const box = openDialog({ title: `원본 보기 · ${node.naturalWidth} × ${node.naturalHeight} px`, wide: true,
    cls: "wk-original", body: [copy], footer: [toggle, btn("닫기", () => box.close(), { kind: "primary" })] });
}

// --- the text --------------------------------------------------------------------------------------------

// A fence or a code span: what is written there is shown as written, so it is neither a picture nor changed.
// The server's rule (wiki_fs.CODE) is the same.
const CODE = /^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^[ \t]{0,3}\1[`~]*[ \t]*\r?$|(?![\s\S]))|(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n)[\s\S])+?(?<!`)\2(?!`)/gm;
const IMAGE = /!\[((?:[^\]\\\n]|\\.)*)\]\(([^()\s]+)\)/g;

// Every picture of `text` (of the page `rel`) that lies within `from..to`, in order.
export function scan(text, rel, from = 0, to = text.length) {
  const code = [...text.matchAll(CODE)].map((m) => [m.index, m.index + m[0].length]);
  const found = [];
  for (const m of text.matchAll(IMAGE)) {
    const at = m.index, end = at + m[0].length;
    if (at < from || end > to || code.some(([a, b]) => at >= a && at < b)) continue;
    let slashes = 0;
    while (text[at - 1 - slashes] === "\\") slashes++;
    if (slashes % 2) continue;   // `\![` is text
    const size = /\\?\|(\d{1,5})$/.exec(m[1]);
    const altRaw = size ? m[1].slice(0, size.index).trimEnd() : m[1];
    found.push({ from: at, to: end, src: m[0], altRaw, alt: altRaw.replace(/\\(.)/g, "$1"),
      width: size ? Number(size[1]) : null, bar: size && size[0].startsWith("\\") ? "\\|" : "|", dest: m[2], name: assetName(rel, m[2]) });
  }
  return found;
}

export const cleanAlt = (value) => String(value).replace(/[[\]|\\\r\n]+/g, " ").replace(/\s+/g, " ").trim();

// The new source of one picture. What is not given stays as it was written; `width: null` takes the width off.
export function rewrite(found, { alt, width, name, inTable = false } = {}) {
  const words = alt === undefined ? found.altRaw : cleanAlt(alt);
  const size = width === undefined ? found.width : width !== null && width >= MIN_WIDTH && width <= MAX_WIDTH ? Math.round(width) : null;
  const dest = name ? found.dest.replace(/[^/]*$/, name) : found.dest;
  return `![${words}${size === null ? "" : `${inTable ? "\\|" : found.bar}${size}`}](${dest})`;
}

// Every picture `old` of the whole text shows `name`; a width wider than the new picture is lowered to it.
export function swapAll(text, rel, old, name, natural = MAX_WIDTH) {
  let out = text;
  for (const found of scan(text, rel).reverse()) {
    if (found.name !== old) continue;
    const width = found.width > natural ? Math.max(MIN_WIDTH, natural) : undefined;
    out = out.slice(0, found.from) + rewrite(found, { name, width }) + out.slice(found.to);
  }
  return out;
}

// What taking the picture out removes: its source, and its line when nothing else is on it.
export function removal(text, found) {
  const start = text.lastIndexOf("\n", found.from - 1) + 1, end = lineEnd(text, found.to);
  if ((text.slice(start, found.from) + text.slice(found.to, end)).trim()) return { from: found.from, to: found.to };
  if (end < text.length) return { from: start, to: end + 1 };
  return { from: Math.max(0, start - 1), to: end };
}

// The one change that turns `before` into `after`, as the editor takes it.
export function changeOf(before, after) {
  let head = 0, tail = 0;
  while (head < before.length && head < after.length && before[head] === after[head]) head++;
  while (tail < before.length - head && tail < after.length - head && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail++;
  return { at: head, del: before.slice(head, before.length - tail), ins: after.slice(head, after.length - tail) };
}

// --- the drawn page ---------------------------------------------------------------------------------------

// The top-level block of the drawn page holding `node`.
function blockOf(root, node) {
  let at = node;
  while (at && at.parentElement?.parentElement !== root) at = at.parentElement;
  return at?.hasAttribute("data-end") ? at : null;
}

// The drawn picture `node` in the text, or null when it cannot be told for certain: the block draws another number of
// pictures than the text has there, or the one at that place is another file.
export function locate(root, node, text, rel) {
  const block = blockOf(root, node);
  if (!block) return null;
  const from = offsetOfLine(text, Number(block.getAttribute("data-line")));
  const to = lineEnd(text, offsetOfLine(text, Number(block.getAttribute("data-end"))));
  const drawn = [...block.querySelectorAll(PICTURES)], found = scan(text, rel, from, to);
  if (drawn.length !== found.length) return null;
  const item = found[drawn.indexOf(node)];
  return item && item.name && node.getAttribute("src")?.endsWith(`/${item.name}`) ? item : null;
}

// --- the selected picture ----------------------------------------------------------------------------------

// host: {alive() (the page is still the one shown), ed (createEditor), rel() -> the page's path, base, closeWindow() (the block view's open field), history(redo),
//        upload(blob), uses(name), keep(name) (the original stays), eraseBlock() -> words or "", erase(old, by, others, change)}
export function createImages(host) {
  const { ed } = host;
  const roots = new Map();   // the drawn pages: stage and preview -> their observers
  let sel = null;            // {root?, node?, index?, name, src, from, card, frame?, handle?, tag?}
  let timer = 0, drag = null;

  const text = () => ed.value();

  // The picture of the selection as the text has it now.
  function current() {
    if (!sel) return null;
    const v = text();
    if (v.slice(sel.from, sel.from + sel.src.length) === sel.src) {
      const same = scan(v, host.rel()).find((item) => item.from === sel.from);
      if (same) return { ...same, inTable: !!tables.find(v, same.from) };
    }
    if (!sel.root || !sel.node?.isConnected) return null;
    const found = locate(sel.root, sel.node, v, host.rel());
    return found && found.name === sel.name ? { ...found, inTable: !!tables.find(v, found.from) } : null;
  }

  // One change of the text for the selected picture; `made(found, text)` gives the new text.
  function commit(made) {
    ed.core.later(() => {
      if (!sel) return;
      const found = current();
      if (!found) { close(); toast(NOT_HERE); return; }
      const before = text(), after = made(found, before);
      if (after === before) return;
      const change = changeOf(before, after);
      // the selection goes into the picture, so that the `그림` tool still finds it
      const inside = found.from + Math.min(2, after.length - found.from);
      sel.from = found.from;
      sel.src = scan(after, host.rel()).find((item) => item.from === found.from)?.src ?? "";
      ed.core.applyDoc({ ...change, before: [found.from, found.from], after: [inside, inside] });
    });
  }

  const edit = (how) => commit((found, v) => v.slice(0, found.from) + rewrite(found, { ...how, inTable: found.inTable }) + v.slice(found.to));

  // What is in a field but not yet written: a press elsewhere takes the card away before the field says `change`.
  function flushFields() {
    const { card, lost } = sel;
    if (lost || !card.alt) return;
    const found = current();
    if (!found) return;
    if (cleanAlt(card.alt.value) !== cleanAlt(found.alt)) edit({ alt: card.alt.value });
    const px = Math.round(Number(card.number.value));
    if (card.number.value !== "" && px !== found.width && px >= MIN_WIDTH && px <= MAX_WIDTH) edit({ width: px });
  }

  // `drop`: what was typed in the card is given up (Esc), or there is no picture left to write it to.
  function close(focus = false, drop = false) {
    const was = sel;
    if (!was) return;
    flushKeys();
    if (drag) endDrag(false);
    if (!drop) flushFields();
    sel = null;
    drag = null;
    was.card.remove();
    was.frame?.remove();
    if (!focus) return;
    const block = was.node?.isConnected && blockOf(was.root, was.node);
    if (block) block.focus({ preventScroll: true });
    else ed.focus();
  }

  // --- the card ------------------------------------------------------------------------------------------

  function cardOf(found, natural) {
    const dimensions = h("span", { class: "wk-imgdims" });
    const widths = PRESETS.map(([word, px]) => btn(word, () => edit({ width: px }), { kind: "small",
      attrs: { "data-key": `wk-img-w${px}`, "data-width": px, "aria-pressed": String(found.width === px) } }));
    widths.push(btn("원본 크기", () => edit({ width: null }), { kind: "small", attrs: { "data-key": "wk-img-w0" } }));
    const number = h("input", { class: "input wk-imgnum", type: "number", min: MIN_WIDTH, max: MAX_WIDTH, step: "1",
      "aria-label": "너비 px", "data-key": "wk-img-num" });
    const setNumber = () => {
      if (number.value === "") return;
      const px = Math.round(Number(number.value));
      if (px >= MIN_WIDTH && px <= MAX_WIDTH) edit({ width: px });
      else toast(`너비는 ${MIN_WIDTH}에서 ${MAX_WIDTH} 사이로 적으세요.`);
    };
    const alt = h("input", { class: "input wk-imgalt", type: "text", maxlength: "300", "data-key": "wk-img-alt" });
    const bare = h("p", { class: "help", id: "wk-img-noalt" }, NO_ALT);
    const setAlt = () => { const now = current(); if (now && cleanAlt(alt.value) !== now.alt) edit({ alt: alt.value }); };
    for (const [input, run] of [[number, setNumber], [alt, setAlt]]) {
      input.addEventListener("change", run);
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); run(); }
      });
    }
    alt.addEventListener("input", () => { bare.hidden = !!alt.value.trim(); });
    number.value = found.width ?? "";
    alt.value = found.alt;
    bare.hidden = !!found.alt;
    const card = h("div", { class: "wk-imgcard", role: "dialog", "aria-label": "그림" },
      !!natural && h("div", { class: "wk-imgrow" }, dimensions, h("span", { class: "grow" }),
        btn("원본 보기", () => originalPicture(sel?.node), { kind: "quiet small", attrs: { "data-key": "wk-img-original" } })),
      h("div", { class: "wk-imgrow" }, h("span", { class: "wk-imgword" }, "너비"), widths,
        h("label", { class: "wk-imgpx" }, number, "px")),
      h("label", { class: "wk-imgfield" }, h("span", { class: "wk-imgword" }, "대체 글"), alt),
      bare,
      h("div", { class: "wk-imgrow" },
        btn("그림 고치기", () => editPicture(), { kind: "small primary", glyph: "edit", attrs: { "data-key": "wk-img-edit" } }),
        btn("자르기", () => editPicture(true), { kind: "small", attrs: { "data-key": "wk-img-crop" } }),
        btn("지우기", () => remove(), { kind: "small", glyph: "trash", attrs: { "data-key": "wk-img-remove" } }),
        h("span", { class: "grow" }),
        btn("닫기", () => close(true), { kind: "quiet small", attrs: { "data-key": "wk-img-close" } })));
    card.addEventListener("click", (e) => e.stopPropagation());
    card.addEventListener("keydown", keys);
    return Object.assign(card, { number, alt, bare, dimensions });
  }

  // Keys on the card and the handle: Esc closes, and the page's own undo still answers.
  function keys(e) {
    e.stopPropagation();
    if (e.isComposing || e.keyCode === 229) return;
    const typing = e.target.matches("input");
    if (e.key === "Escape") {
      e.preventDefault();
      if (drag) endDrag(false); else close(true, true);
    } else if (!typing && (e.ctrlKey || e.metaKey) && !e.altKey && (e.code === "KeyZ" || e.code === "KeyY")) {
      e.preventDefault();
      flushKeys();
      host.history(e.code === "KeyY" || e.shiftKey);
    }
  }

  // The fields follow the text (an undo, a preset); the one being typed in is left alone.
  function refresh() {
    const found = current();
    if (!found) { close(false, true); return; }
    Object.assign(sel, { from: found.from, src: found.src });
    if (document.activeElement !== sel.card.number) sel.card.number.value = found.width ?? "";
    if (!drag && pendingKeys === null && sel.handle) aria(sel.node.offsetWidth);
    if (document.activeElement !== sel.card.alt) { sel.card.alt.value = found.alt; sel.card.bare.hidden = !!found.alt; }
    place();
  }

  function remove() {
    commit((found, v) => {
      const cut = removal(v, found);
      return v.slice(0, cut.from) + v.slice(cut.to);
    });
    close(true, true);
    toast("그림을 지웠습니다", { action: { label: "되돌리기", onclick: () => host.history(false) } });
  }

  function editPicture(crop = false) {
    flushKeys();
    ed.core.later(() => {
      const found = current();
      if (!found) { close(); toast(NOT_HERE); return; }
      const before = text();
      openEditor({
        crop, base: host.base, name: found.name, rel: host.rel(), upload: host.upload,
        uses: () => host.uses(found.name),
        eraseBlock: host.eraseBlock,
        same: scan(before, host.rel()).filter((item) => item.name === found.name).length,
        // the name written where no picture is (code, plain text, `\\.` before the extension): the page would keep
        // the original, and the server, which looks for the 20 letters of the hash, would never erase it
        stays: swapAll(before, host.rel(), found.name, "x").includes(found.name.split(".")[0]),
        apply: ({ name, natural, erase, others }) => {
          if (!host.alive()) throw new Error("다른 문서로 옮겨 적용하지 않았습니다. 문서를 다시 열고 고치세요.");
          const change = () => new Promise((resolve, reject) => ed.core.later(() => {
            const now = text(), target = current() || scan(now, host.rel()).find((item) => item.src === found.src);
            if (!target) { reject(new Error(NOT_HERE)); return; }
            const width = target.width > natural ? Math.max(MIN_WIDTH, natural) : undefined;
            const after = erase ? swapAll(now, host.rel(), found.name, name, natural)
              : now.slice(0, target.from) + rewrite(target, { name, width, inTable: !!tables.find(now, target.from) }) + now.slice(target.to);
            const one = changeOf(now, after);
            if (sel) {
              sel.name = name;
              sel.from = target.from;
              sel.src = scan(after, host.rel()).find((item) => item.from === target.from)?.src ?? "";
            }
            if (!ed.core.applyDoc({ ...one, before: [target.from, target.from], after: [target.from, target.from] })) {
              reject(new Error(NOT_HERE));
              return;
            }
            resolve();
          }));
          if (erase) return host.erase(found.name, name, others, change);
          // without the tick an older wish to erase this original (a change given up before it was saved) is taken
          // back: saving this picture must not arm it
          return change().then(() => { host.keep(found.name); toast("그림을 바꿨습니다"); });
        },
      });
    });
  }

  // --- the frame and the handle ------------------------------------------------------------------------

  // Screen pixels per pixel of the page: the page zoom.
  const zoomOf = (img) => img.getBoundingClientRect().width / (img.offsetWidth || 1) || 1;

  function preview(width) {
    const img = sel.node;
    img.setAttribute("width", String(width));
    sel.tag.textContent = `${width} px`;
    sel.tag.hidden = false;
    place();
    aria(width);
  }

  function aria(width) {
    const now = Math.max(MIN_WIDTH, Math.round(width));
    if (!sel.handle) return;
    sel.handle.setAttribute("aria-valuenow", String(now));
    sel.handle.setAttribute("aria-valuetext", `${now}픽셀`);
  }

  function restore(width) {
    if (width === null) sel.node.removeAttribute("width"); else sel.node.setAttribute("width", width);
    sel.tag.hidden = true;
    aria(sel.node.offsetWidth);
    place();
  }

  function endDrag(keep, exact = false) {
    const was = drag;
    drag = null;
    if (!was || !sel) return;
    if (!keep || was.width === was.start) { restore(was.attr); return; }
    sel.tag.hidden = true;
    const width = exact ? was.width : Math.round(was.width / 10) * 10;
    if (Number(was.attr) === width || width === was.start) { restore(was.attr); return; }
    edit({ width });
  }

  let pendingKeys = null;    // the width the arrow keys have reached, not yet written
  function flushKeys() {
    clearTimeout(timer);
    const width = pendingKeys;
    pendingKeys = null;
    if (width !== null && sel) { sel.tag.hidden = true; edit({ width }); }
  }

  function handleOf(edge) {
    const handle = h("button", { type: "button", class: "wk-imghandle", "data-edge": edge,
      tabindex: edge === "e" ? "0" : "-1", role: "slider", "aria-label": "그림 너비",
      "aria-orientation": "horizontal", "aria-valuemin": String(MIN_WIDTH), "aria-valuemax": String(MAX_WIDTH), "aria-valuenow": "0",
      "aria-valuetext": "0픽셀", "data-key": edge === "e" ? "wk-img-handle" : `wk-img-handle-${edge}` });
    if (edge !== "e") {
      handle.removeAttribute("role");
      for (const key of ["orientation", "valuemin", "valuemax", "valuenow", "valuetext"]) handle.removeAttribute(`aria-${key}`);
      handle.setAttribute("aria-label", `그림 크기 조절 · ${EDGES[edge]}`);
    }
    handle.addEventListener("pointerdown", (e) => {
      if (drag || e.button !== 0 || !sel?.node) return;
      e.preventDefault();
      flushKeys();
      handle.focus({ preventScroll: true });
      handle.setPointerCapture(e.pointerId);
      const width = sel.node.offsetWidth;
      drag = { pointer: e.pointerId, x: e.clientX, y: e.clientY, height: sel.node.offsetHeight, start: width, width, zoom: zoomOf(sel.node), attr: sel.node.getAttribute("width") };
    });
    handle.addEventListener("pointermove", (e) => {
      if (!drag || drag.pointer !== e.pointerId || !sel) return;
      drag.width = dragWidth(edge, drag.start, drag.height, (e.clientX - drag.x) / drag.zoom, (e.clientY - drag.y) / drag.zoom);
      preview(drag.width);
    });
    handle.addEventListener("pointerup", (e) => { if (drag?.pointer === e.pointerId) endDrag(true, e.shiftKey); });
    for (const event of ["pointercancel", "lostpointercapture"]) {
      handle.addEventListener(event, (e) => { if (drag?.pointer === e.pointerId) endDrag(false); });
    }
    handle.addEventListener("click", (e) => e.stopPropagation());
    handle.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 100 : 20;
      const from = pendingKeys ?? sel.node.offsetWidth;
      const to = { ArrowLeft: from - step, ArrowDown: from - step, ArrowRight: from + step, ArrowUp: from + step,
        Home: MIN_WIDTH, End: sel.node.naturalWidth || MAX_WIDTH }[e.key];
      if (to === undefined) { keys(e); return; }
      e.preventDefault();
      e.stopPropagation();
      pendingKeys = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, to));
      preview(pendingKeys);
      clearTimeout(timer);
      timer = setTimeout(flushKeys, 400);
    });
    handle.addEventListener("blur", flushKeys);
    return handle;
  }

  const sheet = () => document.documentElement.getAttribute("data-mode") === "app";

  // The frame over the picture and the card under it, in the drawn page's own scroll space.
  function place() {
    if (!sel?.frame) return;
    const { node, root, frame, card } = sel;
    const at = node.getBoundingClientRect(), box = root.getBoundingClientRect();
    const left = at.left - box.left - root.clientLeft + root.scrollLeft, top = at.top - box.top - root.clientTop + root.scrollTop;
    for (const [name, value] of [["left", left], ["top", top], ["width", at.width], ["height", at.height]]) {
      frame.style.setProperty(name, `${value}px`);
    }
    frame.classList.toggle("compact", at.width < 84 || at.height < 84);
    if (card.dimensions) {
      const label = `원본 ${node.naturalWidth} × ${node.naturalHeight} · 화면 ${node.offsetWidth} px`;
      if (card.dimensions.textContent !== label) card.dimensions.textContent = label;
      card.number.placeholder = String(node.naturalWidth || "");
      for (const button of card.querySelectorAll("[data-width]")) {
        button.setAttribute("aria-pressed", String(button.dataset.width === node.getAttribute("width")));
      }
    }
    if (sheet()) return;   // a phone: the card is a sheet at the bottom (wikiedit.css)
    const wide = card.offsetWidth;
    card.style.setProperty("left", `${Math.max(8, Math.min(left, root.clientWidth - wide - 8))}px`);
    card.style.setProperty("top", `${top + at.height + 20}px`);
  }

  // --- selecting -----------------------------------------------------------------------------------------

  function show(root, node, keyboard = false) {
    close();   // first: what the card before held is written, and the offsets are read after it
    const found = locate(root, node, text(), host.rel());
    if (!found) {
      const card = h("div", { class: "wk-imgcard", role: "dialog", "aria-label": "그림" },
        h("p", { class: "help" }, NOT_HERE),
        h("div", { class: "wk-imgrow" }, btn("닫기", () => close(true), { kind: "small", attrs: { "data-key": "wk-img-close" } })));
      card.addEventListener("click", (e) => e.stopPropagation());
      card.addEventListener("keydown", keys);
      sel = { root, node, card, name: "", src: "", from: -1, lost: true, frame: h("div", { class: "wk-imgsel" }) };
    } else {
      const handles = Object.keys(EDGES).map(handleOf), handle = handles[0], tag = h("span", { class: "wk-imgtag", hidden: true });
      sel = { root, node, name: found.name, src: found.src, from: found.from, handle, tag,
        index: [...root.querySelectorAll(PICTURES)].indexOf(node),
        card: cardOf(found, node.naturalWidth), frame: h("div", { class: "wk-imgsel" }, handles, tag) };
    }
    root.append(sel.frame, sel.card);
    if (sel.handle) aria(node.offsetWidth);
    place();
    if (!node.complete) node.addEventListener("load", () => { if (sel?.node === node) { aria(node.offsetWidth); place(); } }, { once: true });
    // on a phone the sheet covers the lower half: the picture goes to the top
    if (sheet()) node.scrollIntoView({ block: "start" }); else sel.card.scrollIntoView({ block: "nearest" });
    if (keyboard) (sel.handle || sel.card.querySelector("button")).focus({ preventScroll: true });
  }

  // A click or a key on a picture: an open field is closed first and the page drawn again, then the same picture.
  function pick(root, node, keyboard) {
    const open = ed.windowed(), field = ed.field();
    if (!open || !root.contains(field)) { show(root, node, keyboard); return; }
    const inside = scan(text(), host.rel(), open.from, open.to).length;   // drawn again, these come back
    const after = !!(field.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
    const index = [...root.querySelectorAll(PICTURES)].indexOf(node) + (after ? inside : 0);
    host.closeWindow();
    ed.core.later(() => {
      const drawn = root.querySelectorAll(PICTURES)[index];
      if (drawn?.matches("img.wk-img")) show(root, drawn, keyboard);
    });
  }

  // The drawn page changed: the same picture again, by its place and its file.
  function redrawn(root) {
    if (!sel || sel.root !== root) return;
    if (sel.node.isConnected) { if (!sel.lost) refresh(); return; }
    const node = root.querySelectorAll(PICTURES)[sel.index];
    if (sel.lost || !node?.matches("img.wk-img") || !node.getAttribute("src").endsWith(`/${sel.name}`)) { close(false, true); return; }
    sel.node = node;
    if (!sel.frame.isConnected) root.append(sel.frame, sel.card);
    aria(node.offsetWidth);
    refresh();
    if (!node.complete) node.addEventListener("load", () => { if (sel?.node === node) { aria(node.offsetWidth); place(); } }, { once: true });
  }

  function attach(root) {
    root.classList.add("wk-imghost");
    root.addEventListener("click", (e) => {
      const node = e.target.closest?.("img.wk-img");
      // a picture in a link is the link's: the block opens there
      if (!node || node.closest("a, .md-link, .wk-link")) return;
      e.preventDefault();
      e.stopPropagation();
      pick(root, node, false);
    }, true);
    // Shift+Enter on a block: its first picture, and the next one when pressed again.
    root.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || !e.shiftKey || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229) return;
      const block = e.target;
      if (!block.hasAttribute?.("data-end") || block.parentElement?.parentElement !== root) return;
      const pictures = [...block.querySelectorAll("img.wk-img")];
      if (!pictures.length) return;
      e.preventDefault();
      e.stopPropagation();
      pick(root, pictures[(pictures.indexOf(sel?.node) + 1) % pictures.length], true);
    }, true);
    let frame = 0;
    const observer = new MutationObserver((records) => {
      if (records.every((r) => sel && (sel.card.contains(r.target) || sel.frame?.contains(r.target)))) return;
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; redrawn(root); });
    });
    observer.observe(root, { childList: true, subtree: true });
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(() => { if (sel?.root === root) place(); }) : null;
    resize?.observe(root);
    roots.set(root, () => { observer.disconnect(); resize?.disconnect(); cancelAnimationFrame(frame); });
  }

  // --- from the source -----------------------------------------------------------------------------------

  // The picture whose markdown holds the caret, when a text box is in use.
  function atCaret() {
    if (!ed.caret()) return null;
    const off = ed.windowed()?.from || 0, s = off + ed.box.selectionStart, e = off + ed.box.selectionEnd;
    return scan(text(), host.rel()).find((item) => item.name && item.from < s && e < item.to) || null;
  }

  function fromCaret(anchor) {
    const found = atCaret();
    if (!found) return false;
    close();
    const card = cardOf(found, 0);
    sel = { name: found.name, src: found.src, from: found.from, card };
    card.classList.add("wk-imgfloat");
    anchor.append(card);
    card.number.focus({ preventScroll: true });
    return true;
  }

  // A press elsewhere lets the picture go.
  const away = (e) => {
    if (!sel || sel.card.contains(e.target) || sel.frame?.contains(e.target) || e.target.closest?.("dialog, #toasts")) return;
    if (e.target.matches?.("img.wk-img") && roots.size) return;
    close();
  };
  document.addEventListener("pointerdown", away, true);

  return {
    attach, fromCaret,
    atCaret: () => !!atCaret(),
    // The text changed: a card opened from the source follows it.
    changed() { if (sel && !sel.root) requestAnimationFrame(() => { if (sel && !sel.root) refresh(); }); },
    close: () => close(),
    destroy() {
      close();
      for (const off of roots.values()) off();
      roots.clear();
      document.removeEventListener("pointerdown", away, true);
    },
  };
}
