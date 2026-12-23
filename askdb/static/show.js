// Diff, photo, video and link cards of an answer (design 0.7b §1.5, §2.3, §3.2).
// group(cid, entry, n) -> Node | null   the n-th `show` fence of the entry
// rest(cid, entry) -> Node | null       the guessed group, after the answer text
// Everything here comes from the server and reaches the page as text and attributes only. Nothing
// is opened by itself: an address opens from a click, a video plays from its own controls.
import { h, icon, btn, callout, copyText, num } from "./ui.js";
import { app } from "./app.js";
import { imageSizeButton } from "./pictures.js";
import * as diffView from "./diff.js";
import * as files from "./files.js";
import * as gitview from "./gitview.js";
import * as objects from "./dashobj.js";

const IMAGE_FAILED = "사진을 불러오지 못했습니다. 동기화한 뒤 파일이 바뀌었을 수 있습니다.";
const VIDEO_FAILED = "동영상을 불러오지 못했습니다. 동기화한 뒤 파일이 바뀌었을 수 있습니다.";
const SOURCES = { question: "질문에 적은 주소", source: "등록한 웹사이트의 페이지" };
const OUTSIDE = "외부 주소 · 등록하지 않은 주소입니다. 열기 전에 확인합니다";

export function group(cid, entry, n) {
  const found = (entry.shows || []).filter((g) => !g.guessed)[n];
  return found ? draw(entry, found, `${entry.id}-show-${n}`, false) : null;
}

export function rest(cid, entry) {
  const found = (entry.shows || []).find((g) => g.guessed);
  return found ? draw(entry, found, `${entry.id}-show-rest`, true) : null;
}

function draw(entry, found, key, guessed) {
  const items = (found.items || []).map((item, i) => card(entry, item, `${key}-${i}`)).filter(Boolean);
  if (!items.length) return null;
  return h("div", { class: "show-group" },
    guessed && h("p", { class: "help show-guess" }, "질문에서 찾은 대상으로 askdb가 보여 드립니다."),
    items);
}

function card(entry, item, key) {
  switch (item?.kind) {
    case "diff": return diffView.answer(item, key);
    case "log": return gitview.logCard(app, item, key);
    case "code": return gitview.codeCard(app, item, key);
    case "image": return image(entry, item, key);
    case "video": return video(item, key);
    case "file": return fileCard(entry, item, key);
    case "link": return link(item, key);
    case "error": return failure(item);
    default: return null;
  }
}

// --- sizes and routes ------------------------------------------------------------------------

function size(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB"];
  let value = n / 1024, i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
  return `${num(value, value < 10 ? 1 : 0)} ${units[i]}`;
}

const route = (item) => `${app.base()}/media?${new URLSearchParams({ source: item.source, path: item.path })}`;
const caption = (item) => [`${item.source}/${item.path}`, size(item.bytes)].filter(Boolean).join(" · ");

// --- photos and videos -----------------------------------------------------------------------

// The frame keeps a 16:9 box until the picture is there (no jump); a failure is a neutral tile with the reason.
function image(entry, item, key) {
  const frame = h("div", { class: "show-frame" });
  const img = h("img", { class: "show-img", src: route(item), alt: item.path, loading: "lazy", decoding: "async" });
  img.addEventListener("load", () => frame.classList.add("ready"));
  img.addEventListener("error", () => { frame.classList.add("ready"); frame.replaceChildren(h("p", { class: "error show-fail", role: "alert" }, IMAGE_FAILED)); });
  frame.append(img);
  const big = btn("크게 보기", () => zoom(item, big), { kind: "quiet small", glyph: "full", attrs: { "data-key": `${key}-zoom` } });
  // The pin box of the picture goes in its caption (dashobj.js fetches these bytes when it is pinned).
  return objects.markImage(entry, item, h("figure", { class: "show-card show-media" }, frame,
    h("figcaption", { class: "show-cap" }, h("span", { class: "mono show-name" }, caption(item)), big)), route(item));
}

function video(item, key) {
  const frame = h("div", { class: "show-frame ready" });
  const player = h("video", { class: "show-video", controls: true, preload: "metadata", src: route(item),
    "aria-label": item.path, "data-key": `${key}-video` });
  player.addEventListener("error", () => frame.replaceChildren(h("p", { class: "error show-fail", role: "alert" }, VIDEO_FAILED)));
  frame.append(player);
  return h("figure", { class: "show-card show-media" }, frame,
    h("figcaption", { class: "show-cap" }, h("span", { class: "mono show-name" }, caption(item))));
}

// A photo at full size in a dialog of its own (Esc or a click outside closes it); focus goes back.
function zoom(item, opener) {
  const key = opener.getAttribute("data-key");
  const dialog = h("dialog", { class: "show-zoom", "aria-label": item.path });
  const close = btn("닫기", () => dialog.close(), { kind: "quiet small", glyph: "x", attrs: { "data-key": "show-zoom-close" } });
  const img = h("img", { class: "show-zoom-img", src: route(item), alt: item.path, decoding: "async" });
  const body = h("div", { class: "show-zoom-body", tabindex: "0", role: "region", "aria-label": item.path,
    "data-keyscroll": "" }, img);
  img.addEventListener("error", () => body.replaceChildren(h("p", { class: "error show-fail", role: "alert" }, IMAGE_FAILED)));
  dialog.append(h("div", { class: "show-zoom-head" },
    h("span", { class: "mono show-name", title: caption(item) }, caption(item)),
    imageSizeButton(img, "show-zoom-size"), close), body);
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => {
    dialog.remove();
    const back = opener.isConnected ? opener : document.querySelector(`[data-key="${CSS.escape(key)}"]`);
    back?.focus({ preventScroll: true });
  }, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  close.focus({ preventScroll: true });
}

// --- files, links, failures ------------------------------------------------------------------

function fileCard(entry, item, key) {
  const lines = Number(item.lines);
  const text = [`${item.source}/${item.path}`, Number.isFinite(lines) && `${num(lines)}행`]
    .filter(Boolean).join(" · ");
  return h("div", { class: "card show-card show-file" },
    icon("doc"),
    h("span", { class: "mono show-name" }, text),
    btn("열기", () => files.openPanel({ source: item.source, path: item.path, at: entry.at }),
      { kind: "small", attrs: { "data-key": `${key}-open` } }));
}

// The address as the confirmation dialog shows it: decoded unless that would hide something.
function readable(url) {
  try {
    const decoded = decodeURI(String(url));
    if (!/[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁦-⁩﻿]/.test(decoded)) return decoded;
  } catch {
    // Not UTF-8 underneath: shown as written.
  }
  return String(url);
}

function link(item, key) {
  let host = item.host || "";
  try { host = new URL(item.url).hostname; } catch { /* the server's host stays */ }
  const known = item.known === "question" || item.known === "source";
  return h("div", { class: "card show-card show-link" },
    h("div", { class: "show-linkhead" },
      icon("globe"),
      h("strong", { class: "mono show-host", lang: "en", translate: "no" }, host),
      h("div", { class: "row show-actions" },
        btn("열기", () => app.openExternal(item.url, { direct: known }),
          { kind: "small", attrs: { "data-key": `${key}-open`, "aria-label": `새 창에서 열기: ${host}` } }),
        btn("복사", () => copyText(item.url), { kind: "small", glyph: "copy",
          attrs: { "data-key": `${key}-copy`, "aria-label": `주소 복사: ${host}` } }))),
    h("p", { class: "mono url show-url", lang: "en", translate: "no" }, readable(item.url)),
    // Outside the registered sources: the warning glyph and the words 외부 주소, never colour alone.
    h("p", { class: `show-from${known ? "" : " outside"}` }, !known && icon("warn", "s14"), SOURCES[item.known] || OUTSIDE));
}

function failure(item) {
  return callout("info", [
    item.line && h("p", { class: "mono show-line" }, item.line),
    h("p", { class: "show-message" }, item.message || ""),
  ]);
}
