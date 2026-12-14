// What goes into the question box besides typed words (docs/design-chat-images.md): pictures, which are drawn
// again on a canvas before anything else (metadata is gone) and shown in a tray until they are sent, and tables
// copied from a spreadsheet or a web page, which go in as text. Also how both look in the conversation.
import { h, icon, fill, btn, openDialog } from "./ui.js";
import { find, parseGrid, toMarkdown, isSheet } from "./wikitable.js";

export const MAX_PICTURES = 4, MAX_BYTES = 3_000_000, MAX_SIDE = 2000;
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

// A picture file drawn again: {url, data (base64), width, height}. PNG as it is read best; a photo that does not fit
// becomes JPEG on white, then smaller. Throws for what the browser cannot read.
export async function prepare(file) {
  const bitmap = await createImageBitmap(file);
  try {
    let scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    for (let round = 0; round < 8; round += 1, scale *= 0.75) {
      const width = Math.max(1, Math.round(bitmap.width * scale));
      const height = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = h("canvas", { width, height });
      const paint = canvas.getContext("2d");
      paint.drawImage(bitmap, 0, 0, width, height);
      let blob = await encoded(canvas, "image/png");
      if (!blob || blob.size > MAX_BYTES) {
        paint.globalCompositeOperation = "destination-over";  // JPEG has no transparency
        paint.fillStyle = "#fff";
        paint.fillRect(0, 0, width, height);
        blob = await encoded(canvas, "image/jpeg", 0.9);
      }
      if (blob && blob.size <= MAX_BYTES) {
        const url = await dataUrl(blob);
        return { url, data: url.slice(url.indexOf(",") + 1), width, height };
      }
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
  if (files.length && !isSheet(text, data.getData("text/html"))) return { files };
  const grid = parseGrid(text);
  // An empty first column is indented code, not cells: it stays as it was typed.
  if (grid && grid.some((row) => row[0].trim())) return { table: toMarkdown(grid) };
  return files.length ? { text } : {};
}

// `text` in place of the selection; a `table` goes on lines of its own. False when the box would get longer than it
// may be.
export function insert(box, text, table) {
  const value = box.value, start = box.selectionStart ?? value.length, end = box.selectionEnd ?? start;
  const before = table && start > 0 && value[start - 1] !== "\n" ? "\n" : "";
  const made = `${before}${text}${table && end < value.length && value[end] !== "\n" ? "\n" : ""}`;
  const limit = Number(box.getAttribute("maxlength")) || Infinity;
  if (value.length - (end - start) + made.length > limit) return false;
  box.setRangeText(made, start, end, "end");
  box.dispatchEvent(new Event("input"));
  return true;
}

// --- the tray of the composer ---------------------------------------------------------------------

const enlarge = (url, label) => {
  const dialog = openDialog({ title: label, wide: true,
    body: h("img", { class: "pic-full", src: url, alt: label }),
    footer: btn("닫기", () => dialog.close()) });
};

// `list`: [{key, state: "reading"|"ready"|"refused", url, note}]; `support`: what /image-support said, or null while it
// is asked. `remove(item)` takes one out, `mark(on)` says the model reads pictures or takes it back.
export function tray(list, support, { remove, mark }) {
  const ready = list.filter((item) => item.state !== "refused");
  const thumbs = h("ul", { class: "pic-row" }, list.map((item, i) => {
    const label = `붙일 사진 ${i + 1}`;
    return h("li", { class: "pic" },
      item.url ? h("button", { type: "button", class: "pic-open", "aria-label": `${label} 크게 보기`, "data-key": `pic-${item.key}`,
        onclick: () => enlarge(item.url, label) }, h("img", { src: item.url, alt: label }))
        : h("span", { class: "pic-wait" }, item.state === "reading" ? h("span", { class: "spin", "aria-hidden": "true" })
          : icon("x"), h("span", { class: "sr" }, item.state === "reading" ? "사진을 읽는 중" : "읽지 못한 사진")),
      btn(null, () => remove(item), { kind: "iconbtn small pic-x", glyph: "x",
        attrs: { "aria-label": `${label} 빼기`, title: "빼기", "data-key": `pic-x-${item.key}` } }));
  }));
  const refused = list.filter((item) => item.state === "refused");
  return [thumbs,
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
