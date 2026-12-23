// What goes into the question box besides typed words (docs/design-chat-images.md): pictures, which are drawn
// again on a canvas before anything else (metadata is gone) and shown in a tray until they are sent, and tables
// copied from a spreadsheet or a web page, which go in as text. Also how both look in the conversation.
import { mergedGrid } from "./wikimd.js";
import { h, icon, fill, btn, openDialog, toast, num } from "./ui.js";
import { find, parseGrid, toMarkdown, isSheet } from "./wikitable.js";

export const MAX_PICTURES = 20, MAX_BYTES = 3_000_000, MAX_SIDE = 2000;
export const MAX_QUESTION_BYTES = 20_000_000;  // of all pictures of one question, as the server counts them
const SHRINK_SIDES = [1600, 1280, 1024, 800];  // the longest side, tried in turn when the sum is over
export const OVER = `사진이 모두 합쳐 ${MAX_QUESTION_BYTES / 1_000_000}MB를 넘어 보낼 수 없습니다. 사진 수를 줄이거나 작은 사진을 고르세요.`;
const REDRAWN = `사진은 긴 변 2,000px 이하로 다시 그려 보내고, 모두 합쳐 ${MAX_QUESTION_BYTES / 1_000_000}MB를 넘으면 더 줄입니다. `
  + "대화에 보관하는 것도 원본이 아니라 보낸 사진입니다. 끌어 놓거나 Alt+←/→ 로 순서를 바꿉니다.";
const MOVING = "application/x-askdb-picture";  // not "Files": the drop overlay leaves it alone
export const KINDS = ["image/png", "image/jpeg", "image/webp"];
export const isPicture = (file) => KINDS.includes(file.type);
const NOTICE = "사진은 화면에 보이는 그대로 AI에게 전송됩니다. 사진 속 비밀번호·개인정보는 가릴 수 없으니 보내기 전에 확인하세요. "
  + "사진은 이 질문에만 보내고, 이어지는 질문에는 다시 보내지 않습니다.";
const SENT_ONCE = "사진은 이 질문에만 보냈습니다. 이어지는 질문에는 다시 보내지 않습니다.";

// --- preparing a picture --------------------------------------------------------------------------

const encoded = (canvas, type, quality) => new Promise((done) => canvas.toBlob(done, type, quality));

export const dataUrl = (blob) => new Promise((done, fail) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result);
  reader.onerror = () => fail(reader.error);
  reader.readAsDataURL(blob);
});

async function made(blob, width, height) {
  const url = await dataUrl(blob);
  return { url, data: url.slice(url.indexOf(",") + 1), width, height, bytes: blob.size };
}

function drawn(bitmap, scale) {
  const width = Math.max(1, Math.round(bitmap.width * scale));
  const height = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = h("canvas", { width, height });
  const paint = canvas.getContext("2d");
  paint.drawImage(bitmap, 0, 0, width, height);
  return { canvas, paint, width, height };
}

function jpeg({ canvas, paint, width, height }, quality) {
  paint.globalCompositeOperation = "destination-over";  // JPEG has no transparency
  paint.fillStyle = "#fff";
  paint.fillRect(0, 0, width, height);
  return encoded(canvas, "image/jpeg", quality);
}

// `source` again with its longest side at most `side`: JPEG, or PNG where that is no larger (screenshots).
async function reencode(source, side) {
  const bitmap = await createImageBitmap(source);
  try {
    const picture = drawn(bitmap, Math.min(1, side / Math.max(bitmap.width, bitmap.height)));
    const png = source.type === "image/jpeg" ? null : await encoded(picture.canvas, "image/png");
    const photo = await jpeg(picture, 0.85);
    const blob = png && (!photo || png.size <= photo.size) ? png : photo;
    return blob && made(blob, picture.width, picture.height);
  } finally {
    bitmap.close();
  }
}

export const size = (items) => items.reduce((sum, item) => sum + (item.bytes || 0), 0);

// Makes the pictures fit one question, the largest first, each drawn again from the file that was picked
// (`item.source`). `progress(n, of)` before each. False when they still do not fit; none is ever dropped.
export async function fit(items, progress) {
  for (const side of SHRINK_SIDES) {
    if (size(items) <= MAX_QUESTION_BYTES) return true;
    const share = MAX_QUESTION_BYTES / items.length;
    const big = items.filter((item) => item.bytes > share).sort((a, b) => b.bytes - a.bytes);
    for (let n = 0; n < big.length && size(items) > MAX_QUESTION_BYTES; n += 1) {
      progress(n + 1, big.length);
      const smaller = await reencode(big[n].source, side).catch(() => null);
      if (smaller && smaller.bytes < big[n].bytes) Object.assign(big[n], smaller);
    }
  }
  return size(items) <= MAX_QUESTION_BYTES;
}

// A picture file drawn again: {url, data (base64), width, height, bytes, source}. PNG as it is read best; a photo that does not fit
// becomes JPEG on white, then smaller. Throws for what the browser cannot read.
export async function prepare(file) {
  const bitmap = await createImageBitmap(file);
  try {
    let scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    for (let round = 0; round < 8; round += 1, scale *= 0.75) {
      const picture = drawn(bitmap, scale);
      let blob = await encoded(picture.canvas, "image/png");
      if (!blob || blob.size > MAX_BYTES) blob = await jpeg(picture, 0.9);
      if (blob && blob.size <= MAX_BYTES) return { ...await made(blob, picture.width, picture.height), source: file };
    }
    throw new Error("사진이 너무 큽니다");
  } finally {
    bitmap.close();
  }
}

// --- paste ----------------------------------------------------------------------------------------

// What a paste holds: {files} (a screenshot, a copied picture, a file) or {table: markdown} (cells of a spreadsheet
// or a table of a page, which also carry a picture of themselves: the text wins), or {} for the browser's own paste.
export function pasted(data) {
  if (!data) return {};
  const text = data.getData("text/plain") || "";
  const files = [...(data.files || [])];
  const html = data.getData("text/html");
  const rows = mergedGrid(html, text, { allowSimple: true });
  if (rows) return { table: toMarkdown(rows), rows };
  if (files.length && !isSheet(text, html)) return { files };
  const grid = parseGrid(text);
  // Without table metadata, leave tab-indented code alone.
  if (grid && grid.some((row) => row[0].trim())) return { table: toMarkdown(grid), rows: grid };
  return files.length ? { text } : {};
}

// `text` in place of the selection; a `table` goes on lines of its own. False when the box would get longer than it
// may be.
export function insert(box, text, table) {
  const value = box.value, start = box.selectionStart ?? value.length, end = box.selectionEnd ?? start;
  // Adjacent tables need a blank line or the second header becomes a data row.
  const left = value.slice(0, start), right = value.slice(end);
  const before = !table || !left || left.endsWith("\n\n") ? "" : left.endsWith("|\n") ? "\n"
    : left.endsWith("|") ? "\n\n" : left.endsWith("\n") ? "" : "\n";
  const after = !table || right.startsWith("\n\n") ? "" : right.startsWith("\n|") ? "\n"
    : right.startsWith("|") ? "\n\n" : right.startsWith("\n") ? "" : "\n";
  const made = before + text + after;
  const limit = Number(box.getAttribute("maxlength")) || Infinity;
  if (value.length - (end - start) + made.length > limit) return false;
  box.setRangeText(made, start, end, "end");
  box.dispatchEvent(new Event("input"));
  return true;
}

// setRangeText does not enter the native undo stack. Only restore an unchanged paste in its own draft.
const lastPaste = new WeakMap();
export function undoPaste(e, draft) {
  if (e.isComposing || e.altKey || !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "z") return;
  const box = e.currentTarget, last = lastPaste.get(box);
  if (!last || last.draft !== draft || last.undone !== e.shiftKey
      || box.value !== (last.undone ? last.before : last.after)) return;
  e.preventDefault();
  last.undone = !last.undone;
  box.value = last.undone ? last.before : last.after;
  box.setSelectionRange(...(last.undone ? last.selection : last.caret));
  box.dispatchEvent(new Event("input"));
}

export function insertTable(box, found, draft) {
  const before = box.value, selection = [box.selectionStart, box.selectionEnd];
  if (!insert(box, found.table, true)) {
    toast("표를 넣으면 질문 길이 제한(" + num(box.maxLength) + "자)을 넘습니다. 필요한 부분만 복사하세요.");
    return;
  }
  const caret = [box.selectionStart, box.selectionEnd];
  const last = { draft, before, after: box.value, selection, caret, undone: false };
  lastPaste.set(box, last);
  box.focus();
  const count = num(found.rows.length) + "행 × " + num(found.rows[0].length) + "열";
  toast("표를 붙였습니다 · " + count, { action: { label: "표 미리보기", onclick: () => {
    if (document.querySelector("dialog[open]") || !box.isConnected || !box.getClientRects().length
        || lastPaste.get(box) !== last || !box.value.includes(found.table)) {
      toast("입력 내용이 바뀌었습니다. 질문 칸에서 표를 확인하세요.");
      return;
    }
    box.focus();
    const dialog = openDialog({ title: "붙여넣은 표 · " + count, wide: true,
      body: tableViews(split(found.table).tables), footer: btn("닫기", () => dialog.close()) });
  } } });
}

// --- the tray of the composer ---------------------------------------------------------------------

// Keep a full overview on open. Actual pixels are useful for long captures with small text.
export function imageSizeButton(img, key) {
  const toggle = btn("실제 크기", () => {
    toggle.textContent = img.classList.toggle("actual-size") ? "창에 맞추기" : "실제 크기";
  }, { kind: "quiet small", attrs: { "data-key": key } });
  img.addEventListener("error", () => { toggle.disabled = true; });
  return toggle;
}

const enlarge = (url, label) => {
  const img = h("img", { class: "pic-full", src: url, alt: label });
  const dialog = openDialog({ title: label, wide: true, cls: "pic-viewer", body: img,
    footer: [imageSizeButton(img, "pic-size"), btn("닫기", () => dialog.close())] });
};

// `list`: [{key, state: "reading"|"ready"|"refused", url, note, bytes}]; `support`: what /image-support said, or null
// while it is asked. `remove(item)` takes one out, `move(item, to)` puts it at another place, `mark(on)` says the model
// reads pictures or takes it back. `busy` while pictures are still being made smaller.
export function tray(list, support, { remove, move, mark, busy }) {
  const ready = list.filter((item) => item.state !== "refused");
  const thumbs = h("ul", { class: "pic-row" }, list.map((item, i) => {
    const label = `붙일 사진 ${i + 1}`;
    return h("li", { class: "pic", draggable: "true",
      ondragstart: (e) => { e.dataTransfer.setData(MOVING, String(i)); e.dataTransfer.effectAllowed = "move"; },
      ondragover: (e) => { if (e.dataTransfer.types.includes(MOVING)) e.preventDefault(); },
      ondrop: (e) => {
        if (!e.dataTransfer.types.includes(MOVING)) return;
        e.preventDefault();
        const from = list[Number(e.dataTransfer.getData(MOVING))];
        if (from) move(from, i);
      },
      onkeydown: (e) => {
        if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
        e.preventDefault();  // Alt+← is 'back' in a browser
        move(item, i + (e.key === "ArrowLeft" ? -1 : 1));
      } },
      item.url ? h("button", { type: "button", class: "pic-open", "aria-label": `${label} 크게 보기`, "data-key": `pic-${item.key}`,
        "aria-keyshortcuts": "Alt+ArrowLeft Alt+ArrowRight",
        onclick: () => enlarge(item.url, label) }, h("img", { src: item.url, alt: label, draggable: "false" }))
        : h("span", { class: "pic-wait" }, item.state === "reading" ? h("span", { class: "spin", "aria-hidden": "true" })
          : icon("x"), h("span", { class: "sr" }, item.state === "reading" ? "사진을 읽는 중" : "읽지 못한 사진")),
      btn(null, () => remove(item), { kind: "iconbtn small pic-x", glyph: "x",
        attrs: { "aria-label": `${label} 빼기`, title: "빼기", "data-key": `pic-x-${item.key}` } }));
  }));
  const refused = list.filter((item) => item.state === "refused");
  return [list.length > refused.length && h("p", { class: "help pic-count" }, `사진 ${list.length - refused.length}/${MAX_PICTURES}`),
    thumbs,
    !busy && size(ready) > MAX_QUESTION_BYTES && h("p", { class: "pic-why", role: "alert" }, OVER),
    ready.length > 0 && h("p", { class: "help" }, REDRAWN),
    refused.length > 0 && h("div", { role: "status" }, refused.map((item) => h("p", { class: "help" }, item.note))),
    ready.length > 0 && h("p", { class: "help" }, NOTICE),
    ready.length > 0 && support && !support.ok && h("div", { class: "pic-no", role: "alert" },
      h("p", { class: "pic-why" }, support.reason),
      support.declarable && btn("이 모델은 사진을 읽습니다", () => mark(true),
        { kind: "small", attrs: { "data-key": "pic-mark" } })),
    ready.length > 0 && support?.ok && support.declared && h("div", { class: "row" },
      h("p", { class: "help grow" }, `${support.model} 모델은 사진을 읽는 모델로 표시해 두었습니다.`),
      btn("표시 해제", () => mark(false), { kind: "quiet small", attrs: { "data-key": "pic-unmark" } }))];
}

// --- in the conversation --------------------------------------------------------------------------

// The pictures of a question: `url(name)` is where one is read from.
export function sent(images, url, { again }) {
  if (!images?.length) return null;
  return h("div", { class: "q-pics" },
    h("ul", { class: "pic-row" }, images.map((image, i) => {
      const label = `첨부한 사진 ${i + 1}`;
      return h("li", { class: "pic" }, h("button", { type: "button", class: "pic-open", "aria-label": `${label} 크게 보기`,
        onclick: () => enlarge(url(image.name), label) },
      h("img", { src: url(image.name), alt: label, loading: "lazy" })));
    })),
    h("p", { class: "help" }, SENT_ONCE),
    btn("다시 첨부", again, { kind: "quiet small", glyph: "clip" }));
}

// A question with its tables taken out, and the tables: {text, tables: [{rows, align}]}.
export function split(question) {
  const lines = question.split("\n"), kept = [], tables = [];
  let at = 0;
  for (let i = 0; i < lines.length; i += 1) {
    const found = lines[i].trimStart().startsWith("|") ? find(question, at) : null;
    if (found && found.from === at) {
      tables.push(found);
      kept.push(`[표 ${tables.length}]`);
      while (at + lines[i].length < found.to) { at += lines[i].length + 1; i += 1; }
    } else kept.push(lines[i]);
    at += lines[i].length + 1;
  }
  return { text: kept.join("\n"), tables };
}

export function tableViews(tables) {
  return tables.map(({ rows, align }, n) => {
    const cls = (i) => (align[i] === "right" ? "n" : align[i] === "center" ? "c" : null);
    return h("div", { class: "tablecard q-table" },
      h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": `질문에 붙인 표 ${n + 1}` },
        h("table", null,
          h("caption", null, `표 ${n + 1}`),
          h("thead", null, h("tr", null, rows[0].map((cell, i) => h("th", { class: cls(i), scope: "col" }, cell)))),
          h("tbody", null, rows.slice(1).map((row) => h("tr", null, row.map((cell, i) => h("td", { class: cls(i) }, cell))))))));
  });
}
