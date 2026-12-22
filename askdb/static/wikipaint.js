// The picture editor (design wiki image edit §3): crop, rotate, arrows, boxes, text and hiding on a canvas. A picture
// is never changed in place: 적용 draws a new one, which is uploaded under its own name, and hidden places are painted
// over in its pixels (there are no layers). Nothing is uploaded or written before 적용.
import { h, btn, openDialog, callout, fill, num, toast } from "./ui.js";
import { assetUrl } from "./wikiview.js";

const MAX_AREA = 16_000_000, MAX_SIDE = 8192;      // of the picture worked on (the canvas limit of iOS)
const MAX_BYTES = 10_000_000;                      // of the saved picture (the server's limit)
const MAX_STEPS = 100, MIN_MARK = 8;
const COLORS = [["빨강", "#E5484D", "#FFFFFF"], ["노랑", "#FFC53D", "#111111"], ["파랑", "#3E63DD", "#FFFFFF"], ["검정", "#111111", "#FFFFFF"]];
const NAMES = { arrow: "화살표", box: "상자", text: "글자", solid: "가림", mosaic: "모자이크" };
const TOOLS = [["move", "이동"], ["crop", "자르기"], null, ["arrow", "화살표"], ["box", "상자"], ["text", "글자"], null,
  ["solid", "칠해서 가리기"], ["mosaic", "모자이크"]];
const HIDES = new Set(["solid", "mosaic"]);
const BROKEN = "이 그림은 여기서 고칠 수 없습니다.";
const CANVAS_HELP = "그림 편집 영역. 도구를 고른 뒤 화살표 키로 옮기고 Alt와 화살표 키로 크기를 바꿉니다.";

// --- geometry: everything is kept in the pixels of the picture as loaded (unturned, uncut) --------------------

export const viewSize = ({ rot, crop }) => (rot % 180 ? [crop.h, crop.w] : [crop.w, crop.h]);

// The matrix (for setTransform) from picture pixels to the turned and cut picture.
export function matrixOf({ rot, crop: c }) {
  if (rot === 90) return [0, 1, -1, 0, c.h + c.y, -c.x];
  if (rot === 180) return [-1, 0, 0, -1, c.w + c.x, c.h + c.y];
  if (rot === 270) return [0, -1, 1, 0, -c.y, c.w + c.x];
  return [1, 0, 0, 1, -c.x, -c.y];
}

export function toView({ x, y }, state) {
  const [a, b, c, d, e, f] = matrixOf(state);
  return { x: a * x + c * y + e, y: b * x + d * y + f };
}

// A step in the view as a step in the picture.
export function toBaseStep(dx, dy, rot) {
  if (rot === 90) return [dy, -dx];
  if (rot === 180) return [-dx, -dy];
  if (rot === 270) return [-dy, dx];
  return [dx, dy];
}

export function toBase({ x, y }, state) {
  const [a, b, c, d, e, f] = matrixOf(state);   // turns only: the inverse is the transpose
  return { x: a * (x - e) + b * (y - f), y: c * (x - e) + d * (y - f) };
}

const rectOf = (m) => ({ x: Math.min(m.x1, m.x2), y: Math.min(m.y1, m.y2), w: Math.abs(m.x2 - m.x1), h: Math.abs(m.y2 - m.y1) });

// A hiding rectangle covers whole pixels, outward: no pixel of what it hides is left partly seen.
export function wholeRect(m) {
  const x = Math.floor(Math.min(m.x1, m.x2)), y = Math.floor(Math.min(m.y1, m.y2));
  return { x, y, w: Math.ceil(Math.max(m.x1, m.x2)) - x, h: Math.ceil(Math.max(m.y1, m.y2)) - y };
}

const sizesOf = (base) => {
  const long = Math.max(base.width, base.height);
  return { stroke: Math.max(3, Math.round(long / 250)), font: Math.max(16, Math.round(long / 40)) };
};

const family = () => getComputedStyle(document.body).fontFamily;
const fontOf = (base) => `600 ${sizesOf(base).font}px ${family()}`;

// The box of a text mark in picture pixels: it was upright in the view of the turn it was made in.
function textRect(ctx, m, base) {
  ctx.save();
  ctx.font = fontOf(base);
  const w = ctx.measureText(m.text).width, hi = sizesOf(base).font * 1.25;
  ctx.restore();
  const [dx, dy] = toBaseStep(w, hi, m.turn);
  return rectOf({ x1: m.x1, y1: m.y1, x2: m.x1 + dx, y2: m.y1 + dy });
}

// --- drawing: the same for the screen and the file ----------------------------------------------------------

function mosaic(ctx, base, m) {
  const r = wholeRect(m);
  const x = Math.max(0, r.x), y = Math.max(0, r.y);
  const w = Math.min(base.width, r.x + r.w) - x, hi = Math.min(base.height, r.y + r.h) - y;
  if (w <= 0 || hi <= 0) return;
  const block = Math.max(16, Math.ceil(Math.min(w, hi) / 6));   // the short side never has more than 6 cells
  const small = h("canvas");
  small.width = Math.ceil(w / block);
  small.height = Math.ceil(hi / block);
  const down = small.getContext("2d");
  down.imageSmoothingQuality = "high";
  down.drawImage(base, x, y, w, hi, 0, 0, small.width, small.height);   // of the picture, never of other marks
  ctx.clearRect(x, y, w, hi);   // a see-through picture: nothing of the original stays underneath
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(small, x, y, w, hi);
  ctx.imageSmoothingEnabled = true;
}

function arrow(ctx, m, width) {
  const dx = m.x2 - m.x1, dy = m.y2 - m.y1, long = Math.hypot(dx, dy);
  if (!long) return;
  const head = Math.min(width * 5, long), ux = dx / long, uy = dy / long;
  const bx = m.x2 - ux * head, by = m.y2 - uy * head;
  ctx.beginPath();
  ctx.moveTo(m.x1, m.y1);
  ctx.lineTo(bx, by);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(m.x2, m.y2);
  ctx.lineTo(bx - uy * head / 2, by + ux * head / 2);
  ctx.lineTo(bx + uy * head / 2, by - ux * head / 2);
  ctx.closePath();
  ctx.fill();
}

// `ctx` is at the identity; `scale` is screen (or file) pixels per pixel of the view.
export function paint(ctx, base, state, scale = 1) {
  const c = state.crop, { stroke, font } = sizesOf(base);
  ctx.save();
  ctx.setTransform(...matrixOf(state).map((n) => n * scale));
  ctx.beginPath();
  ctx.rect(c.x, c.y, c.w, c.h);
  ctx.clip();
  ctx.drawImage(base, 0, 0);
  // Hiding first, the solid over the mosaic: whatever the order they were made in, nothing brings back what a solid
  // covers. Arrows, boxes and words are drawn on top.
  for (const m of state.marks) if (m.kind === "mosaic") mosaic(ctx, base, m);
  ctx.fillStyle = "#000000";
  for (const m of state.marks) {
    if (m.kind !== "solid") continue;
    const r = wholeRect(m);
    ctx.fillRect(r.x, r.y, r.w, r.h);
  }
  for (const m of state.marks) {
    if (HIDES.has(m.kind)) continue;
    const contrast = COLORS.find((color) => color[1] === m.color)?.[2] || "#FFFFFF";
    ctx.save();
    ctx.strokeStyle = ctx.fillStyle = m.color;
    ctx.lineWidth = stroke;
    ctx.lineCap = "round";
    if (m.kind === "arrow") arrow(ctx, m, stroke);
    else if (m.kind === "box") { const r = rectOf(m); ctx.strokeRect(r.x, r.y, r.w, r.h); }
    else {
      ctx.translate(m.x1, m.y1);
      const [a, b] = toBaseStep(1, 0, m.turn), [d, e] = toBaseStep(0, 1, m.turn);
      ctx.transform(a, b, d, e, 0, 0);
      ctx.font = fontOf(base);
      ctx.textBaseline = "top";
      ctx.lineJoin = "round";
      ctx.lineWidth = Math.max(2, Math.round(font / 8));
      ctx.strokeStyle = contrast;
      ctx.strokeText(m.text, 0, font * 0.1);
      ctx.fillText(m.text, 0, font * 0.1);
    }
    ctx.restore();
  }
  ctx.restore();
}

// --- loading ------------------------------------------------------------------------------------------------

// Whether a GIF, WebP or PNG moves. Reads block by block, never past the end, with a hard cap on the steps.
export function moves(bytes) {
  const d = new Uint8Array(bytes);
  const word = (at, n) => String.fromCharCode(...d.subarray(at, at + n));
  if (word(0, 4) === "RIFF") return word(12, 4) === "VP8X" && !!(d[20] & 0x02);
  if (d[0] === 0x89 && word(1, 3) === "PNG") {
    for (let at = 8, i = 0; at + 8 <= d.length && i < 100000; i++) {
      const size = d[at] * 16777216 + (d[at + 1] << 16) + (d[at + 2] << 8) + d[at + 3], type = word(at + 4, 4);
      if (type === "acTL") return true;
      if (type === "IDAT") return false;
      at += 12 + size;
    }
    return false;
  }
  if (word(0, 3) !== "GIF") return false;
  const table = (flags) => (flags & 0x80 ? 3 * (2 << (flags & 7)) : 0);
  let at = 13 + table(d[10]), frames = 0;
  const skip = () => { while (at < d.length && d[at]) at += d[at] + 1; at += 1; };
  for (let i = 0; at < d.length && i < 100000; i++) {
    if (d[at] === 0x21) { at += 2; skip(); }
    else if (d[at] === 0x2c) {
      if (++frames > 1) return true;
      at += 10 + table(d[at + 9]) + 1;
      skip();
    } else break;
  }
  return false;
}

// The picture as a canvas at the size worked on; an Image turns a camera's photo the right way up.
async function load(url) {
  const img = new Image();
  img.src = url;
  await img.decode();
  const wide = img.naturalWidth, high = img.naturalHeight;
  const scale = Math.min(1, Math.sqrt(MAX_AREA / (wide * high)), MAX_SIDE / Math.max(wide, high));
  const base = h("canvas");
  base.width = Math.max(1, Math.floor(wide * scale));
  base.height = Math.max(1, Math.floor(high * scale));
  const ctx = base.getContext("2d");
  if (!ctx) throw new Error(BROKEN);
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(img, 0, 0, base.width, base.height);
  ctx.getImageData(0, 0, 1, 1);   // a canvas too big to be made fails here
  return { base, shrunk: scale < 1 };
}

// --- saving -------------------------------------------------------------------------------------------------

const blobOf = (canvas, type, quality) => new Promise((resolve, reject) =>
  canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("그림을 만들지 못했습니다."))), type, quality));

// A fresh encode of the flattened picture: no layers, no EXIF, no place where it was taken.
export async function encode(base, state, jpeg) {
  const [w, hi] = viewSize(state);
  const full = h("canvas");
  full.width = w;
  full.height = hi;
  paint(full.getContext("2d"), base, state, 1);
  let blob = await blobOf(full, jpeg ? "image/jpeg" : "image/png", 0.9);
  let scale = 1, out = full;
  for (let round = 0; blob.size > MAX_BYTES && round < 5; round++) {
    if (round) scale *= 0.75;
    out = h("canvas");
    out.width = Math.max(1, Math.round(w * scale));
    out.height = Math.max(1, Math.round(hi * scale));
    const ctx = out.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, out.width, out.height);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(full, 0, 0, out.width, out.height);
    blob = await blobOf(out, "image/jpeg", 0.85);
  }
  return { blob, width: out.width, height: out.height, shrunk: scale < 1 };
}

// --- the dialog ---------------------------------------------------------------------------------------------

// opts: {base, name, rel, upload(blob), uses(), eraseBlock() -> words or "", same (uses on this page), stays,
//        apply({name, natural, erase, others})}
export function openEditor(opts) {
  let dialog = null, work = null;   // work: the running editor, once the picture is loaded
  const body = h("div", { class: "imged" }, h("p", { class: "help", role: "status" }, "그림을 불러오는 중…"));
  const foot = h("div", { class: "imged-foot" });
  const closeButton = () => btn("닫기", () => dialog.close(), { attrs: { "data-key": "imged-close" } });
  fill(foot, closeButton());
  const mine = () => body.isConnected;
  dialog = openDialog({ title: "그림 고치기", wide: true, cls: "imgedit", body: [body], footer: [foot],
    guard: () => (work ? work.guard() : true), onClose: () => work?.stop() });

  const broken = () => { fill(body, h("p", { class: "message", role: "alert" }, BROKEN)); fill(foot, closeButton()); };

  async function begin() {
    const url = assetUrl(opts.base, opts.name);
    const loaded = await load(url);
    if (!mine()) return;
    work = editor(opts, loaded, { body, foot, dialog });
  }

  async function start() {
    if (!/\.(gif|webp|png)$/.test(opts.name)) { await begin(); return; }
    const bytes = await (await fetch(assetUrl(opts.base, opts.name))).arrayBuffer();
    if (!mine()) return;
    if (!moves(bytes)) { await begin(); return; }
    fill(body, h("p", { class: "message" }, "움직이는 그림입니다. 고치면 첫 장면만 남는 멈춘 그림이 됩니다."));
    fill(foot, btn("취소", () => dialog.close(), { attrs: { "data-key": "imged-cancel" } }),
      btn("멈춘 그림으로 고치기", () => { fill(foot, closeButton()); begin().catch(broken); },
        { kind: "primary", attrs: { "data-key": "imged-still" } }));
  }

  start().catch(broken);
}

function editor(opts, { base, shrunk }, { body, foot, dialog }) {
  const full = { x: 0, y: 0, w: base.width, h: base.height };
  const steps = [{ rot: 0, crop: full, marks: [] }];
  let at = 0, seq = 0;
  let tool = "move", color = COLORS[0][1], zoom = 1, scale = 1;
  let selected = 0;            // the id of the selected mark
  let drag = null;             // {state (as drawn while dragging), …}
  let field = null;            // the text input of 글자, while open
  let cropFrom = null;         // the crop when the tool was taken up (Esc puts it back)
  let frame = 0, asking = false, saving = false, stopped = false;
  let uses = null, erase = null, others = true, usesFailed = false;   // erase: null follows the marks

  const state = () => drag?.state || steps[at];
  const dirty = () => at > 0;
  const markOf = (id) => state().marks.find((m) => m.id === id);

  // --- history ---------------------------------------------------------------------------------------------

  function push(next, words) {
    steps.splice(at + 1);
    steps.push(next);
    if (steps.length > MAX_STEPS) steps.splice(1, 1);   // the first stays: undo ends at the picture itself
    at = steps.length - 1;
    update(words);
  }

  function goTo(n) {
    closeField(false);
    drag = null;
    at = Math.max(0, Math.min(n, steps.length - 1));
    if (!markOf(selected)) selected = 0;
    update(n < 0 ? "" : "되돌린 상태입니다.");
  }

  const withMarks = (marks) => ({ ...state(), marks });
  const withMark = (mark) => withMarks(state().marks.map((m) => (m.id === mark.id ? mark : m)));

  // --- words -----------------------------------------------------------------------------------------------

  const nameOf = (m, i) => `${NAMES[m.kind]} ${i + 1}${m.kind === "text" ? ` “${m.text.slice(0, 12)}”` : ""}`;

  const bounds = (m) => (m.kind === "text" ? textRect(ctx, m, base) : rectOf(m));

  function viewRect(r, s = state()) {
    const a = toView({ x: r.x, y: r.y }, s), b = toView({ x: r.x + r.w, y: r.y + r.h }, s);
    return rectOf({ x1: a.x, y1: a.y, x2: b.x, y2: b.y });
  }

  function about(id) {
    const i = state().marks.findIndex((m) => m.id === id);
    if (i < 0) return "";
    const r = viewRect(bounds(state().marks[i]));
    return `${nameOf(state().marks[i], i)}: 가로 ${Math.round(r.w)}, 세로 ${Math.round(r.h)}, 왼쪽 ${Math.round(r.x)}, 위 ${Math.round(r.y)}`;
  }

  // --- the parts -------------------------------------------------------------------------------------------

  const canvas = h("canvas", { class: "imged-canvas", tabindex: "0", role: "img", "aria-label": CANVAS_HELP, "data-key": "imged-canvas" });
  const ctx = canvas.getContext("2d");
  const holder = h("div", { class: "imged-holder" }, canvas);
  const port = h("div", { class: "imged-port" }, holder);
  const status = h("p", { class: "imged-status help", role: "status", "aria-live": "polite" });
  const chips = h("div", { class: "imged-marks" });
  const size = h("span", { class: "imged-size" });
  const under = h("div", { class: "imged-under" });

  const toolButton = ([key, label]) => btn(label, (e) => chooseTool(key, e.detail === 0), { kind: "small",
    attrs: { "data-key": `imged-tool-${key}`, "data-tool": key, "aria-pressed": "false" } });
  const tools = TOOLS.map((item) => (item ? toolButton(item) : h("span", { class: "imged-sep", role: "separator" })));
  const turnLeft = btn("↺", () => turn(270), { kind: "small", attrs: { "aria-label": "왼쪽으로 돌리기", title: "왼쪽으로 돌리기", "data-key": "imged-left" } });
  const turnRight = btn("↻", () => turn(90), { kind: "small", attrs: { "aria-label": "오른쪽으로 돌리기", title: "오른쪽으로 돌리기", "data-key": "imged-right" } });
  const swatches = COLORS.map(([word, value]) => {
    const swatch = h("button", { type: "button", class: "imged-color", role: "radio", "aria-label": word, title: word,
      "aria-checked": String(value === color), "data-key": `imged-color-${value.slice(1)}`, onclick: () => setColor(value) });
    swatch.style.setProperty("--wk-swatch", value);
    return swatch;
  });
  const palette = h("div", { class: "imged-colors", role: "radiogroup", "aria-label": "색" }, swatches);
  const undoButton = btn("실행 취소", () => goTo(at - 1), { kind: "small", attrs: { "data-key": "imged-undo" } });
  const redoButton = btn("다시 실행", () => goTo(at + 1), { kind: "small", attrs: { "data-key": "imged-redo" } });
  const zoomButtons = [["맞춤", 1], ["2배", 2]].map(([word, value]) => btn(word, () => { zoom = value; layout(); },
    { kind: "small", attrs: { "data-key": `imged-zoom-${value}`, "data-zoom": value, "aria-pressed": "false" } }));
  const toolbar = h("div", { class: "imged-tools", role: "toolbar", "aria-label": "그림 도구" }, tools,
    h("span", { class: "imged-sep", role: "separator" }), turnLeft, turnRight,
    h("span", { class: "imged-sep", role: "separator" }), palette,
    h("span", { class: "imged-sep", role: "separator" }), undoButton, redoButton,
    h("span", { class: "imged-sep", role: "separator" }), zoomButtons);

  const stops = () => [...toolbar.querySelectorAll("button:not([disabled])")];
  const rove = (button) => { for (const other of toolbar.querySelectorAll("button")) other.setAttribute("tabindex", other === button ? "0" : "-1"); };
  toolbar.addEventListener("focusin", (e) => rove(e.target));
  toolbar.addEventListener("keydown", (e) => {
    const all = stops(), i = all.indexOf(e.target);
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: all.length - 1 }[e.key];
    if (i < 0 || to === undefined) return;
    e.preventDefault();
    all[(to + all.length) % all.length].focus();
  });

  fill(body,
    shrunk && h("p", { class: "help" }, `큰 그림이라 ${num(base.width)} × ${num(base.height)} px로 줄여서 고칩니다.`),
    toolbar, port,
    h("div", { class: "imged-row" }, h("span", { class: "imged-word" }, "표시:"), chips, size),
    status, under);
  rove(stops()[0]);

  // --- the footer ------------------------------------------------------------------------------------------

  const cancelButton = () => btn("취소", () => { if (guard()) dialog.close(); }, { attrs: { "data-key": "imged-cancel" } });
  const applyButton = btn("적용", () => apply(), { kind: "primary", attrs: { "data-key": "imged-apply" } });

  function footer() {
    if (!asking) { fill(foot, cancelButton(), applyButton); return; }
    fill(foot, h("span", { class: "imged-ask", role: "alert" }, "고친 내용을 버릴까요?"),
      btn("계속 고치기", () => { asking = false; footer(); canvas.focus(); }, { attrs: { "data-key": "imged-keep" } }),
      btn("버리기", () => { at = 0; asking = false; dialog.close(); }, { kind: "danger", attrs: { "data-key": "imged-discard" } }));
    foot.querySelector("[data-key=imged-keep]").focus();
  }

  // Whether the dialog may close now (취소, ×, Esc).
  function guard() {
    if (field) { closeField(false); return false; }
    if (saving) return false;
    if (!dirty()) return true;
    asking = true;
    footer();
    return false;
  }

  // --- the original ----------------------------------------------------------------------------------------

  const hidden = () => state().marks.some((m) => m.kind === "solid");
  const blocked = () => (opts.stays ? "이 문서의 코드나 글에도 이 그림의 파일 이름이 적혀 있어 원본이 남습니다."
    : usesFailed ? "이 그림을 쓰는 곳을 확인하지 못해 원본을 지울 수 없습니다." : opts.eraseBlock());
  const erasing = () => !blocked() && !!uses && (erase ?? hidden());

  let underShown = "", ticked = false;   // ticked: what the person sees
  function paintUnder() {
    const why = blocked(), on = erasing();
    ticked = on;
    const mosaics = state().marks.some((m) => m.kind === "mosaic");
    const shown = JSON.stringify([why, on, others, hidden(), mosaics, !!uses]);
    if (shown === underShown) return;
    underShown = shown;
    const tick = h("input", { type: "checkbox", checked: on, disabled: !!why || !uses, "data-key": "imged-erase",
      onchange: (e) => { erase = e.target.checked; paintUnder(); } });
    const pages = uses ? uses.pages : [];
    const titles = pages.map((p) => p.title).join(", ") + (uses?.more ? ` 외 ${num(uses.more)}곳` : "");
    const holders = [];
    if (uses) {
      if (pages.length && !others) holders.push(`문서 ${num(pages.length + uses.more)}곳`);
      if (uses.trash) holders.push(`휴지통의 문서 ${num(uses.trash)}개`);
      if (uses.drafts) holders.push(`저장하지 않은 초안 ${num(uses.drafts)}개`);
    }
    fill(under,
      h("div", { class: "imged-erase" },
        h("label", { class: "imged-check" }, tick, h("span", null, "원본 그림 지우기")),
        h("div", { class: "imged-more" },
          h("p", { class: "help" }, "문서를 저장하면 원본 그림 파일을 휴지통을 거치지 않고 바로 지웁니다. 되돌릴 수 없습니다. 지운 뒤에 실행 취소나 ‘이전 버전’으로 돌아가면 그림이 깨져 보입니다."),
          why && h("p", { class: "help" }, why),
          on && opts.same > 1 && h("p", { class: "help" }, `이 문서의 같은 그림 ${num(opts.same)}곳을 모두 바꿉니다.`),
          on && pages.length > 0 && h("label", { class: "imged-check" },
            h("input", { type: "checkbox", checked: others, "data-key": "imged-others", onchange: (e) => { others = e.target.checked; paintUnder(); } }),
            h("span", null, `다른 문서도 바꾸기 — 이 그림을 쓰는 문서 ${num(pages.length + uses.more)}곳: ${titles}`)),
          on && holders.length > 0 && h("p", { class: "help" }, `${holders.join(", ")}가 이 그림을 쓰고 있어, 그것들이 없어질 때까지 원본이 남습니다.`),
          h("p", { class: "help" }, "지워지지 않는 것: 이미 만든 백업과 내보내기 파일, 다른 곳에 복사한 그림, 이미 본 사람의 브라우저 사본(하루까지)."))),
      hidden() && !on && callout("warn", h("p", { class: "message" }, "원본을 지우지 않으면 가리기 전 그림이 그대로 남습니다.")),
      mosaics && callout("warn", h("p", { class: "message" }, "모자이크는 글자를 완전히 숨기지 못할 수 있습니다. 비밀번호나 주민등록번호는 '칠해서 가리기'를 쓰세요.")));
  }

  // --- the screen ------------------------------------------------------------------------------------------

  // What is shown: while cropping, the whole turned picture with the outside dimmed.
  const shownState = () => (tool === "crop" ? { ...state(), crop: full } : state());

  function layout() {
    const [w, hi] = viewSize(shownState());
    const room = Math.max(120, port.clientWidth - 16), high = Math.max(120, port.clientHeight - 16);
    const fit = Math.min(2, room / w, high / hi);
    scale = fit * zoom;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const ratio = Math.min(dpr, Math.sqrt(MAX_AREA / (w * scale * hi * scale)));
    canvas.width = Math.max(1, Math.round(w * scale * ratio));
    canvas.height = Math.max(1, Math.round(hi * scale * ratio));
    canvas.style.setProperty("width", `${w * scale}px`);
    canvas.style.setProperty("height", `${hi * scale}px`);
    canvas.toggleAttribute("data-pan", tool === "move" && zoom > 1);
    for (const button of zoomButtons) button.setAttribute("aria-pressed", String(Number(button.dataset.zoom) === zoom));
    draw();
  }

  function draw() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (stopped) return;
      const s = shownState(), [w] = viewSize(s), k = canvas.width / w;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      paint(ctx, base, s, k);
      const line = k / scale;   // canvas pixels per screen pixel
      const onCanvas = (r) => { const v = viewRect(r, s); return [v.x * k, v.y * k, v.w * k, v.h * k]; };
      if (tool === "crop") {
        const [x, y, cw, ch] = onCanvas(state().crop);
        ctx.fillStyle = "rgba(0, 0, 0, 0.55)";
        ctx.beginPath();
        ctx.rect(0, 0, canvas.width, canvas.height);
        ctx.rect(x, y, cw, ch);
        ctx.fill("evenodd");
        ctx.strokeStyle = "#FFFFFF";
        ctx.lineWidth = 2 * line;
        ctx.strokeRect(x, y, cw, ch);
        ctx.fillStyle = "#FFFFFF";
        ctx.strokeStyle = "#172033";
        for (const [hx, hy] of handlePoints([x, y, cw, ch])) {
          const reach = Math.min(8 * line, cw / 5, ch / 5);
          ctx.beginPath();
          ctx.arc(Math.max(reach, Math.min(canvas.width - reach, hx)), Math.max(reach, Math.min(canvas.height - reach, hy)), reach - line > 0 ? reach - line : reach, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
      } else if (markOf(selected)) {
        const [x, y, mw, mh] = onCanvas(bounds(markOf(selected)));
        ctx.lineWidth = 2 * line;
        for (const [dash, stroke] of [[[], "#FFFFFF"], [[6 * line, 4 * line], "#111111"]]) {
          ctx.setLineDash(dash);
          ctx.strokeStyle = stroke;
          ctx.strokeRect(x - 2 * line, y - 2 * line, mw + 4 * line, mh + 4 * line);
        }
        ctx.setLineDash([]);
      }
    });
  }

  const handlePoints = ([x, y, w, hi]) => [[x, y], [x + w / 2, y], [x + w, y], [x, y + hi / 2], [x + w, y + hi / 2],
    [x, y + hi], [x + w / 2, y + hi], [x + w, y + hi]];

  // Everything around the canvas, after the state or the tool changed.
  function update(words = "") {
    for (const button of tools) if (button.dataset.tool) button.setAttribute("aria-pressed", String(button.dataset.tool === tool));
    for (const swatch of swatches) {
      const on = swatch.dataset.key === `imged-color-${color.slice(1)}`;
      swatch.setAttribute("aria-checked", String(on));
    }
    undoButton.disabled = at === 0;
    redoButton.disabled = at === steps.length - 1;
    fill(chips, state().marks.map((m, i) => btn(nameOf(m, i), () => select(m.id), { kind: "small",
      attrs: { "data-key": `imged-mark-${m.id}`, "aria-pressed": String(m.id === selected) } })));
    if (!state().marks.length) fill(chips, h("span", { class: "help" }, "없음"));
    const [w, hi] = viewSize(state());
    size.textContent = `${num(Math.round(w))} × ${num(Math.round(hi))} px`;
    status.textContent = words;
    paintUnder();
    layout();
  }

  function select(id, focus = true) {
    selected = id;
    if (tool === "crop") tool = "move";
    update(about(id));
    if (focus) canvas.focus({ preventScroll: true });
  }

  function chooseTool(key, keyboard) {
    closeField(true);
    tool = key;
    canvas.removeAttribute("data-edge");
    if (key === "crop") { selected = 0; cropFrom = state().crop; }
    update(key === "crop" ? "테두리의 점을 끌어 범위를 조절하세요. 안쪽을 끌면 이동합니다. Enter로 정하고 Esc로 되돌립니다." : "");
    if (keyboard && (key === "text" || NAMES[key])) addInMiddle(key);
  }

  function setColor(value) {
    color = value;
    const m = markOf(selected);
    if (m && !HIDES.has(m.kind) && m.color !== value) push(withMark({ ...m, color: value }), about(m.id));
    else update();
  }

  function turn(by) {
    closeField(true);
    push({ ...state(), rot: (state().rot + by) % 360 }, "90도 돌렸습니다.");
  }

  // --- making marks ----------------------------------------------------------------------------------------

  const clamp = (p) => ({ x: Math.max(0, Math.min(base.width, p.x)), y: Math.max(0, Math.min(base.height, p.y)) });

  function add(mark) {
    seq += 1;
    selected = seq;
    const made = { ...mark, id: seq };
    push(withMarks([...state().marks, made]));
    status.textContent = about(seq);
  }

  // A quarter of the view, in its middle.
  function addInMiddle(kind) {
    const s = state(), [w, hi] = viewSize(s);
    if (kind === "text") { openField({ x: w * 0.4, y: hi * 0.45 }); return; }
    const a = clamp(toBase({ x: w * 0.375, y: hi * 0.375 }, s)), b = clamp(toBase({ x: w * 0.625, y: hi * 0.625 }, s));
    add({ kind, x1: a.x, y1: a.y, x2: b.x, y2: b.y, color });
    canvas.focus({ preventScroll: true });
  }

  function openField(view) {
    closeField(true);
    const s = state(), point = clamp(toBase(view, s));
    const input = h("input", { class: "input imged-text", type: "text", maxlength: "200", "aria-label": "넣을 글자", "data-key": "imged-text" });
    input.style.setProperty("left", `${Math.min(view.x * scale, Math.max(0, canvas.clientWidth - 180))}px`);
    input.style.setProperty("top", `${view.y * scale}px`);
    field = { input, point, turn: s.rot };
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") { e.preventDefault(); closeField(true); canvas.focus({ preventScroll: true }); }
      else if (e.key === "Escape") { e.preventDefault(); closeField(false); canvas.focus({ preventScroll: true }); }
    });
    input.addEventListener("blur", () => closeField(true));
    holder.append(input);
    input.focus({ preventScroll: true });
  }

  function closeField(keep) {
    const was = field;
    if (!was) return;
    field = null;
    const words = was.input.value.trim();
    was.input.remove();
    if (keep && words) add({ kind: "text", text: words, turn: was.turn, x1: was.point.x, y1: was.point.y, x2: was.point.x, y2: was.point.y, color });
  }

  // --- the pointer -----------------------------------------------------------------------------------------

  const viewPoint = (e) => {
    const box = canvas.getBoundingClientRect(), [w, hi] = viewSize(shownState());
    return { x: (e.clientX - box.left) * w / (box.width || 1), y: (e.clientY - box.top) * hi / (box.height || 1) };
  };

  function markAt(view) {
    const marks = state().marks, slack = 8 / scale;
    const order = [...marks.filter((m) => m.kind === "mosaic"), ...marks.filter((m) => m.kind === "solid"), ...marks.filter((m) => !HIDES.has(m.kind))];
    return order.reverse().find((m) => {
      const r = viewRect(bounds(m));
      return view.x >= r.x - slack && view.x <= r.x + r.w + slack && view.y >= r.y - slack && view.y <= r.y + r.h + slack;
    }) || null;
  }

  const moved = (m, dx, dy) => ({ ...m, x1: m.x1 + dx, y1: m.y1 + dy, x2: m.x2 + dx, y2: m.y2 + dy });

  // The crop as a rectangle of the view of the whole picture, and back.
  const cropView = () => viewRect(state().crop, shownState());

  function cropOf(r) {
    const s = shownState(), [w, hi] = viewSize(s);
    const x1 = Math.max(0, Math.min(w, r.x1)), x2 = Math.max(0, Math.min(w, r.x2));
    const y1 = Math.max(0, Math.min(hi, r.y1)), y2 = Math.max(0, Math.min(hi, r.y2));
    const a = toBase({ x: x1, y: y1 }, s), b = toBase({ x: x2, y: y2 }, s), box = rectOf({ x1: a.x, y1: a.y, x2: b.x, y2: b.y });
    const x = Math.round(box.x), y = Math.round(box.y);
    return { x, y, w: Math.round(box.x + box.w) - x, h: Math.round(box.y + box.h) - y };
  }

  function cropHit(from) {
    const r = cropView(), reach = 22 / scale;
    const edge = (value, a, b) => {
      const slack = Math.min(reach, (b - a) / 3);
      return Math.abs(value - a) <= slack ? "a" : Math.abs(value - b) <= slack ? "b" : "";
    };
    const ex = from.y >= r.y - reach && from.y <= r.y + r.h + reach ? edge(from.x, r.x, r.x + r.w) : "";
    const ey = from.x >= r.x - reach && from.x <= r.x + r.w + reach ? edge(from.y, r.y, r.y + r.h) : "";
    const [w, hi] = viewSize(shownState());
    const whole = r.w >= w - 1 && r.h >= hi - 1;
    const inside = !whole && from.x > r.x && from.x < r.x + r.w && from.y > r.y && from.y < r.y + r.h;
    return { crop: r, ex, ey, mode: ex || ey ? "edge" : inside ? "move" : "new" };
  }

  canvas.addEventListener("pointerdown", (e) => {
    if (drag || !e.isPrimary || e.button !== 0 || saving || canvas.hasAttribute("data-pan") && e.pointerType === "touch") return;
    e.preventDefault();
    if (field) { closeField(true); return; }
    canvas.focus({ preventScroll: true });
    const from = viewPoint(e), before = steps[at];
    if (tool === "text") { openField(from); return; }
    canvas.setPointerCapture(e.pointerId);
    if (tool === "move") {
      const hit = markAt(from);
      selected = hit?.id || 0;
      if (hit) drag = { from, before, state: before, mark: hit };
      update(about(selected));
      return;
    }
    if (tool === "crop") {
      drag = { from, before, state: before, ...cropHit(from) };
      return;
    }
    drag = { from, before, state: before, kind: tool };
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!e.isPrimary) return;
    if (!drag) {
      if (tool === "crop") {
        const { ex, ey, mode } = cropHit(viewPoint(e));
        canvas.dataset.edge = ex && ey ? (ex === ey ? "nwse" : "nesw") : ex ? "ew" : ey ? "ns" : mode;
      } else canvas.removeAttribute("data-edge");
      return;
    }
    const to = viewPoint(e), s = drag.before;
    const dx = to.x - drag.from.x, dy = to.y - drag.from.y;
    drag.moved = drag.moved || Math.hypot(dx, dy) * scale > 3;
    if (!drag.moved) return;
    if (drag.mark) {
      const [bx, by] = toBaseStep(dx, dy, s.rot);
      drag.state = { ...s, marks: s.marks.map((m) => (m.id === drag.mark.id ? moved(drag.mark, bx, by) : m)) };
    } else if (drag.crop) {
      const r = drag.crop, [w, hi] = viewSize(shownState());
      let next;
      if (drag.mode === "move") {
        const x = Math.max(0, Math.min(w - r.w, r.x + dx)), y = Math.max(0, Math.min(hi - r.h, r.y + dy));
        next = { x1: x, y1: y, x2: x + r.w, y2: y + r.h };
      } else if (drag.mode === "edge") {
        next = { x1: drag.ex === "a" ? Math.min(r.x + dx, r.x + r.w - MIN_MARK) : r.x, x2: drag.ex === "b" ? Math.max(r.x + r.w + dx, r.x + MIN_MARK) : r.x + r.w,
          y1: drag.ey === "a" ? Math.min(r.y + dy, r.y + r.h - MIN_MARK) : r.y, y2: drag.ey === "b" ? Math.max(r.y + r.h + dy, r.y + MIN_MARK) : r.y + r.h };
      } else next = { x1: drag.from.x, y1: drag.from.y, x2: to.x, y2: to.y };
      drag.state = { ...s, crop: cropOf(next) };
    } else {
      const a = clamp(toBase(drag.from, s)), b = clamp(toBase(to, s));
      drag.made = { kind: drag.kind, x1: a.x, y1: a.y, x2: b.x, y2: b.y, color };
      drag.state = { ...s, marks: [...s.marks, { ...drag.made, id: -1 }] };
    }
    draw();
  });

  const release = (keep) => {
    const was = drag;
    drag = null;
    if (!was) return;
    if (!keep || !was.moved) { draw(); return; }
    if (was.made) {
      const r = rectOf(was.made);
      const small = was.kind === "arrow" ? Math.hypot(r.w, r.h) < MIN_MARK : r.w < MIN_MARK || r.h < MIN_MARK;
      if (small) update("너무 작아 만들지 않았습니다.");
      else add(was.made);
    } else if (was.crop) {
      const c = was.state.crop;
      if (c.w < MIN_MARK || c.h < MIN_MARK) update("너무 작게 자를 수 없습니다.");
      else push(was.state, `잘랐습니다: 가로 ${num(c.w)}, 세로 ${num(c.h)}`);
    } else {
      push(was.state);
      status.textContent = about(selected);
    }
  };
  canvas.addEventListener("pointerup", (e) => { if (e.isPrimary) release(true); });
  canvas.addEventListener("pointercancel", (e) => { if (e.isPrimary) release(false); });

  // --- keys ------------------------------------------------------------------------------------------------

  let run = null;   // a run of arrow keys is one step

  canvas.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey) return;
    const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (tool === "crop") {
      if (e.key === "Enter") { e.preventDefault(); tool = "move"; update("자르기를 정했습니다."); return; }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        tool = "move";
        if (cropFrom && cropFrom !== state().crop) push({ ...state(), crop: cropFrom }, "자르기를 되돌렸습니다.");
        else update("");
        return;
      }
    }
    if (e.key === "Enter" && tool !== "move" && tool !== "crop") { e.preventDefault(); addInMiddle(tool); return; }
    const m = markOf(selected);
    if (e.key === "Escape" && m) { e.preventDefault(); e.stopPropagation(); selected = 0; update("선택을 풀었습니다."); return; }
    if ((e.key === "Delete" || e.key === "Backspace") && m) {
      e.preventDefault();
      selected = 0;
      push(withMarks(state().marks.filter((other) => other.id !== m.id)), "표시를 지웠습니다.");
      return;
    }
    if (!arrows || (!m && tool !== "crop")) return;
    e.preventDefault();
    const by = (e.shiftKey ? 10 : 1) / scale, dx = arrows[0] * by, dy = arrows[1] * by;
    const s = state(), key = `${tool === "crop" ? "crop" : m.id} ${e.altKey}`;
    let next;
    if (tool === "crop") {
      const r = cropView(), [w, hi] = viewSize(shownState());
      const x = e.altKey ? r.x : Math.max(0, Math.min(w - r.w, r.x + dx)), y = e.altKey ? r.y : Math.max(0, Math.min(hi - r.h, r.y + dy));
      next = { ...s, crop: cropOf({ x1: x, y1: y, x2: x + Math.max(MIN_MARK, r.w + (e.altKey ? dx : 0)), y2: y + Math.max(MIN_MARK, r.h + (e.altKey ? dy : 0)) }) };
    } else {
      const [bx, by2] = toBaseStep(dx, dy, s.rot);
      if (e.altKey && m.kind === "text") return;
      next = withMark(e.altKey ? { ...m, x2: m.x2 + bx, y2: m.y2 + by2 } : moved(m, bx, by2));
    }
    const words = tool === "crop" ? () => `자르기: 가로 ${num(state().crop.w)}, 세로 ${num(state().crop.h)}` : () => about(m.id);
    if (run === key && at > 0) { steps[at] = next; update(); } else push(next);
    run = key;
    status.textContent = words();
  });
  canvas.addEventListener("keyup", (e) => { if (!e.key.startsWith("Arrow") && e.key !== "Alt" && e.key !== "Shift") run = null; });
  canvas.addEventListener("blur", () => { run = null; });

  // The dialog's own keys: its undo (the page's history stays where it is) and Esc, which never closes by itself.
  const box = document.getElementById("dlg");
  const onKey = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.code === "KeyZ" || e.code === "KeyY")) {
      if (field) return;   // the input's own undo
      e.preventDefault();
      e.stopPropagation();
      run = null;
      goTo(at + (e.code === "KeyY" || e.shiftKey ? 1 : -1));
    } else if (e.key === "Escape" && !e.defaultPrevented) {
      e.preventDefault();   // kept from the dialog: asked first
      e.stopPropagation();
      if (field) { closeField(false); canvas.focus({ preventScroll: true }); return; }
      if (asking) { asking = false; footer(); canvas.focus({ preventScroll: true }); return; }
      if (guard()) dialog.close();
    }
  };
  box.addEventListener("keydown", onKey);
  // a file dropped here would otherwise replace the whole page in the browser
  const noDrop = (e) => e.preventDefault();
  box.addEventListener("dragover", noDrop);
  box.addEventListener("drop", noDrop);
  const unload = (e) => { if (dirty()) { e.preventDefault(); e.returnValue = ""; } };
  addEventListener("beforeunload", unload);
  const resize = typeof ResizeObserver === "function" ? new ResizeObserver(() => layout()) : null;
  resize?.observe(port);

  // --- applying --------------------------------------------------------------------------------------------

  async function apply() {
    closeField(true);
    const first = steps[0], now = state();
    if (!dirty() || JSON.stringify(now) === JSON.stringify(first)) { at = 0; dialog.close(); return; }
    if (saving) return;
    saving = true;
    applyButton.disabled = true;
    applyButton.setAttribute("aria-busy", "true");
    dialog.setError(null);
    const removing = erasing();
    try {
      // a tick the person saw that cannot be kept (a save stopped meanwhile) is said, not dropped in silence
      if (ticked && !removing) {
        paintUnder();
        throw new Error(`${blocked()} 다시 적용하면 그림만 바꿉니다.`);
      }
      const made = await encode(base, now, /\.jpg$/.test(opts.name));
      const reply = await opts.upload(made.blob);
      if (stopped) return;
      if (reply.name === opts.name) {   // the marks changed no pixel (a solid over black): nothing to put in
        at = 0;
        saving = false;
        dialog.close();
        toast("그림이 그대로여서 바꾸지 않았습니다.");
        return;
      }
      await opts.apply({ name: reply.name, natural: made.width, erase: removing, others: removing && others && uses.pages.length > 0 });
      if (made.shrunk) toast(`그림이 커서 ${num(made.width)} × ${num(made.height)} px로 줄여 저장했습니다.`, { ms: 8000 });
      at = 0;
      saving = false;
      dialog.close();
    } catch (error) {
      saving = false;
      applyButton.disabled = false;
      applyButton.removeAttribute("aria-busy");
      if (!stopped) dialog.setError(error);
    }
  }

  // 적용 waits until the tick has been shown: it is never decided for the person before it is seen
  applyButton.disabled = true;
  const looked = () => { if (!stopped) { paintUnder(); applyButton.disabled = false; } };
  opts.uses().then((found) => { uses = found; looked(); }, () => { usesFailed = true; looked(); });
  footer();
  if (opts.crop) chooseTool("crop", false); else update();

  return {
    guard,
    stop() {
      stopped = true;
      cancelAnimationFrame(frame);
      resize?.disconnect();
      box.removeEventListener("keydown", onKey);
      box.removeEventListener("dragover", noDrop);
      box.removeEventListener("drop", noDrop);
      removeEventListener("beforeunload", unload);
    },
  };
}
