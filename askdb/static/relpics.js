// 관련 그림 · 표 under an answer: the pictures and tables of the documents behind it (the server chose and stored
// them; nothing here calls a model). Thumbnails come from the answer's own routes and load when they come near the
// screen; an original is fetched only when the person asks for it in the large view; a sensitive item stays a
// placeholder until the person opens it. Pictures go to a model only through 그림 읽기 and its consent (imgread.js).
import { h, btn, icon, fill, toast, copyText, openDialog, openMenu, iconButton, busy, errorCallout, skeleton, num,
  confirmDialog, dataTable } from "./ui.js";
import { consentDialog } from "./imgread.js";
import * as files from "./files.js";
import { MARKER, WHY, items, pictureMap, label, where, placeWords, plainText, viewerKey } from "./relpicskeys.js";

export { plainText, viewerKey };

const FIRST = { strip: 6, pictures: 12 };
const enc = encodeURIComponent;
const thumbUrl = (entryUrl, id) => `${entryUrl}/related/${enc(id)}/thumb`;
const pictures = (entry) => items(entry).filter((i) => i.kind === "image");
const shownKey = (entry, item) => `${entry.id}:${item.id}`;
const revealed = new Set();  // sensitive items the person opened (answer id : item id), for this page's life

// --- thumbnails that load near the screen ----------------------------------------------------------

const pending = new Set();
let watcher = null;

function loadNow(img) {
  if (!pending.delete(img)) return;
  watcher?.unobserve(img);
  img.src = img.getAttribute("data-src");
}

function lazy(img, src) {
  img.setAttribute("data-src", src);
  if (pending.size > 400) for (const old of [...pending]) if (!old.isConnected) { pending.delete(old); watcher?.unobserve(old); }
  pending.add(img);
  if (typeof IntersectionObserver !== "function") { loadNow(img); return; }
  watcher ||= new IntersectionObserver((seen) => {
    for (const one of seen) if (one.isIntersecting) loadNow(one.target);
  }, { rootMargin: "320px 0px" });
  watcher.observe(img);
}

// Paper has every picture: the ones still waiting load before the print window takes the page.
addEventListener("beforeprint", () => {
  for (const img of [...pending]) {
    if (img.isConnected) loadNow(img);
    else { pending.delete(img); watcher?.unobserve(img); }
  }
});

const size = (item) => (Number.isInteger(item.w) && Number.isInteger(item.h) && item.w > 0 && item.h > 0
  ? { w: item.w, h: item.h } : { w: 400, h: 300 });

// The frame keeps the picture's shape before it arrives (no jump): one of four shapes.
function shape(item) {
  const { w, h: high } = size(item);
  const ratio = w / high;
  return ratio > 1.6 ? "rp-r-wide" : ratio > 1.15 ? "rp-r-std" : ratio > 0.85 ? "rp-r-sq" : "rp-r-tall";
}

const missing = () => h("span", { class: "rp-missing" }, icon("image"), h("span", null, "작은 그림 없음"));

function thumbImg(item, entryUrl) {
  const { w, h: high } = size(item);
  const img = h("img", { class: "rp-img", alt: item.alt || label(item) || "문서 속 그림", width: String(w), height: String(high),
    decoding: "async", draggable: "false" });
  img.addEventListener("error", () => { pending.delete(img); img.replaceWith(missing()); }, { once: true });
  lazy(img, thumbUrl(entryUrl, item.id));
  return img;
}

const whyChip = (item) => WHY[item.why] && h("span", { class: `chip rp-why rp-why-${item.why}` }, WHY[item.why]);

function caption(item, tag = "figcaption") {
  return h(tag, { class: "rp-cap" },
    h("span", { class: "rp-place" }, [item.doc?.source, placeWords(item)].filter(Boolean).join(" · ") || "문서 속 자료"), whyChip(item),
    item.caption && h("span", { class: "rp-text", title: item.caption }, item.caption));
}

// '민감 자료': nothing of the picture is fetched until 보기.
function sensitiveBox(item, key, onShow, tag = "div") {
  return h(tag, { class: "rp-sensitive" }, icon("lock"), h("span", { class: "rp-sens-word" }, "민감 자료"),
    btn("보기", onShow, { kind: "small", attrs: { "data-key": `${key}-show`,
      "aria-label": `민감 자료 보기: ${placeWords(item) || "문서 속 자료"}` } }));
}

// --- one item --------------------------------------------------------------------------------------

function assetActions(ctx, item) {
  const key = `${ctx.entry.id}-asset-${item.id}`;
  const menu = iconButton("more", `${item.kind === "image" ? "그림" : "표"} ${item.id} 관리`, () => openMenu(menu, [
    { label: "원문 보기", icon: "doc", key: key + "-open", onSelect: () => openDocument(ctx.app, item) },
    { label: "이 답변에서 삭제", key: key + "-output", onSelect: () => setVisibility(ctx, item, "output", true) },
    { label: "동기화에서 제외", key: key + "-source", onSelect: () => setVisibility(ctx, item, "source", true) },
  ]), { tip: "원문 보기 · 제외" });
  menu.setAttribute("aria-haspopup", "menu");
  menu.setAttribute("data-key", key);
  const method = item.kind === "table" ? "자동 복원 · 원문과 다를 수 있음"
    : ["read", "agreed", "conflict"].includes(item.status) ? "모델이 읽음 · 원문과 다를 수 있음" : "원문에서 추출";
  return h("div", { class: "rp-asset" }, h("span", { class: "help" }, method), menu);
}

async function setVisibility(ctx, selection, scope, hidden) {
  const { app, cid, entryUrl } = ctx;
  const project = app.state.id;
  const selected = Array.isArray(selection) ? selection : [selection];
  if (!selected.length || ctx.saving) return;
  const ids = selected.map(i => i.id);
  const batch = selected.every(i => i.kind === "image");
  const url = entryUrl + "/related/" + (batch ? "" : enc(ids[0]) + "/") + "visibility";
  const source = scope === "source";
  const noun = batch ? `그림 ${num(ids.length)}장` : "표 1개";
  const label = hidden ? (source ? "동기화에서 제외" : "이 답변에서 삭제") : (source ? "동기화 제외 취소" : "이 답변에 복원");
  ctx.saving = true;
  try {
    let effect;
    if (hidden && source) {
      const query = batch ? "?" + ids.map(i => "ids=" + enc(i)).join("&") : "";
      const impact = await app.api(url + query);
      if (project !== app.state.id || (cid !== app.state.cid && !ctx.entry.board)) return;
      const same = batch ? "파일명이 달라도 내용이 같은 그림을" : "이 표를";
      effect = `이 프로젝트의 자료 ${num(impact.uses)}곳과 관련 답변 ${num(impact.answers)}개에 쓰였습니다. `
        + `${same} 모든 답변과 자료 검색에서 빼고, 다음 동기화에서도 제외합니다.`;
    } else if (hidden) {
      effect = "이 답변에서만 삭제합니다. 다른 답변과 다음 동기화에는 영향을 주지 않습니다.";
    } else {
      effect = source ? "저장된 답변에 복원합니다. 자료 검색에는 다음 전체 동기화 후 다시 나타납니다." : "이 답변에 다시 표시합니다.";
    }
    if (!await confirmDialog({ title: `${label} · ${noun}`, ok: label, danger: hidden,
      text: effect + (hidden ? " 원본 파일과 이미 만든 위키·공유 파일은 그대로입니다." : "") })) return;
    if (app.state.id !== project) return;
    const result = await app.api(url, "POST", { ...(batch ? { ids } : {}), scope, hidden, confirm: true });
    try { await app.refreshRelated(cid, scope, project); }
    catch {
      toast("변경을 저장했습니다. 화면을 다시 불러와 주세요.");
      return true;
    }
    if (app.state.id !== project) return;
    const changed = selected.filter(i => result.changed_ids?.includes(i.id));
    const action = hidden && changed.length ? { label: "되돌리기", onclick: () => {
      if (app.state.id === project && cid === app.state.cid) setVisibility(ctx, changed, scope, false);
      else toast("원래 대화의 제외 목록에서 복원할 수 있습니다.");
    } } : null;
    toast(result.sync_needed ? "제외를 취소했습니다. 자료 검색에는 전체 동기화 후 반영됩니다."
      : hidden ? (source ? "동기화에서 제외했습니다." : "이 답변에서 삭제했습니다.") : "복원했습니다.", { action });
    return true;
  } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
  finally { ctx.saving = false; }
}

function removedAssets(ctx) {
  const gone = ctx.entry.related_hidden || [];
  if (!gone.length) return null;
  return h("details", { class: "rp-undo" }, h("summary", null, `제외한 그림 · 표 ${num(gone.length)}개`),
    gone.map((item) => h("div", { class: "rp-asset" },
      h("span", { class: "help", title: [item.id, item.actor, item.at].join(" · ") },
        [`${item.kind === "image" ? "그림" : "표"} ${item.position ? num(item.position) : item.id}`,
          item.scope === "source" ? "동기화 제외" : "이 답변에서 삭제"].join(" · ")),
      btn("되돌리기", () => setVisibility(ctx, item, item.scope, false), { kind: "small",
        attrs: { "aria-label": `${item.id} 제외 되돌리기`, "data-key": `${ctx.entry.id}-undo-${item.id}` } }))));
}

function pictureCell(ctx, item) {
  const key = `${ctx.entry.id}-rp-${item.id}`;
  const figure = h("figure", { class: "rp-item", role: "listitem" });
  const paint = (focus) => {
    const hidden = item.sensitive && !revealed.has(shownKey(ctx.entry, item));
    fill(figure,
      hidden ? sensitiveBox(item, key, () => { revealed.add(shownKey(ctx.entry, item)); paint(true); })
        : h("button", { type: "button", class: "rp-thumb", "aria-haspopup": "dialog", "data-key": key,
          "aria-label": `${label(item) || placeWords(item) || "그림"} 크게 보기`,
          onclick: () => ctx.open(item) }, h("span", { class: "rp-frame rp-r-std" }, thumbImg(item, ctx.entryUrl))),
      caption(item), assetActions(ctx, item));
    if (focus) figure.querySelector(".rp-thumb")?.focus({ preventScroll: true });
  };
  paint(false);
  return figure;
}

function miniTable(item) {
  const head = Array.isArray(item.header) ? item.header : [];
  const rows = (Array.isArray(item.rows) ? item.rows : []).slice(0, 5);
  return h("div", { class: "rp-tablewrap", tabindex: "0", role: "region", "aria-label": `표 미리보기: ${label(item) || placeWords(item)}` },
    h("table", { class: "rp-mini" },
      head.length > 0 && h("thead", null, h("tr", null, head.map((c) => h("th", { scope: "col" }, String(c ?? ""))))),
      h("tbody", null, rows.map((row) => h("tr", null, (Array.isArray(row) ? row : []).map((c) => h("td", null, String(c ?? ""))))))));
}

function tableCell(ctx, item) {
  const key = `${ctx.entry.id}-rp-${item.id}`;
  const figure = h("figure", { class: "rp-item rp-tablecard", role: "listitem" });
  const paint = (focus) => {
    const hidden = item.sensitive && !revealed.has(shownKey(ctx.entry, item));
    const more = Number.isInteger(item.n_rows) && item.n_rows > (item.rows || []).length;
    fill(figure,
      hidden ? sensitiveBox(item, key, () => { revealed.add(shownKey(ctx.entry, item)); paint(true); })
        : [miniTable(item), h("div", { class: "rp-tablefoot" },
          h("span", { class: "rp-rows" }, more ? `${num(item.n_rows)}행 중 ${num((item.rows || []).length)}행` : `${num((item.rows || []).length)}행`),
          btn("표 열기", () => openTable(ctx, item), { kind: "quiet small", glyph: "table",
            attrs: { "data-key": `${key}-open`, "aria-haspopup": "dialog" } }))],
      caption(item), assetActions(ctx, item));
    if (focus) figure.querySelector(`[data-key="${key}-open"]`)?.focus({ preventScroll: true });
  };
  paint(false);
  return figure;
}

async function openTable(ctx, item) {
  const box = h("div", { class: "stack" }, skeleton());
  const dialog = openDialog({ title: label(item) || "표", wide: true, body: box,
    footer: btn("닫기", () => dialog.close(), { attrs: { "data-key": "rp-table-close" } }) });
  let data;
  try {
    data = await ctx.app.api(`${ctx.entryUrl}/related/${enc(item.id)}/table`);
  } catch (error) {
    fill(box, errorCallout(error, "표를 불러오지 못했습니다."));
    return;
  }
  const rows = (Array.isArray(data.rows) ? data.rows : []).map((r) => (Array.isArray(r) ? r : []));
  const head = Array.isArray(data.header) ? data.header.map((c) => String(c ?? "")) : [];
  const wide = Math.max(head.length, ...rows.map((r) => r.length), 1);
  const columns = Array.from({ length: wide }, (_, i) => head[i] || `열 ${i + 1}`);
  const result = { columns, rows: rows.map((r) => Array.from({ length: wide }, (_, i) => (r[i] === undefined ? null : r[i]))) };
  fill(box,
    h("p", { class: "help" }, [placeWords({ ...item, doc: data.doc || item.doc, locator: data.locator || item.locator }),
      Number.isInteger(data.n_rows) ? `${num(data.n_rows)}행` : ""].filter(Boolean).join(" · ")),
    data.note && h("p", { class: "rp-note", role: "note" }, icon("info"), h("span", null, data.note)),
    dataTable(result, { first: 50, key: `rp-table-${item.id}`, label: `표: ${label(item) || placeWords(item)}`, card: false }));
}

// --- the section under an answer -------------------------------------------------------------------

const docKey = (item) => `${item.doc?.source || ""}/${item.doc?.path || ""}`;

export function strip(app, cid, entry, entryUrl) {
  const all = items(entry);
  const undo = removedAssets({ app, cid, entry, entryUrl });
  if (!all.length) return undo;
  const mode = entry.related_mode === "pictures" ? "pictures" : "strip";
  const first = FIRST[mode];
  const ctx = { app, cid, entry, entryUrl, open: (item) => openViewer(app, cid, entry, entryUrl, pictures(entry).indexOf(item)) };
  const headId = `rp-head-${entry.id}`;
  let open = false, docChoice = "", pageChoice = "", selecting = false, saving = false;
  const picked = new Set();
  const current = () => all.filter(i => (!docChoice || docKey(i) === docChoice) && (!pageChoice || where(i) === pageChoice));
  const pickable = () => current().filter(i => i.kind === "image");
  const key = name => `${entry.id}-rp-${name}`;

  const grid = h("div", { class: `rp-grid rp-${mode}`, role: "list", "aria-labelledby": headId });
  const more = btn("더 보기", () => { open = !open; paint(); if (open) grid.children[first]?.querySelector("button")?.focus({ preventScroll: true }); },
    { kind: "quiet small", attrs: { "data-key": `${entry.id}-rp-more`, "aria-expanded": "false" } });

  const select = btn("그림 선택", () => {
    selecting = !selecting;
    picked.clear();
    paint();
  }, { kind: "small", attrs: { "data-key": key("select"), "aria-pressed": "false" } });
  const pickAll = h("input", { type: "checkbox", "data-key": key("all"), onchange: () => {
    picked.clear();
    if (pickAll.checked) for (const i of pickable()) picked.add(i.id);
    update();
  } });
  const total = h("span", { class: "rp-picked", role: "status" });
  async function submit(scope, button) {
    if (saving || !picked.size) return;
    saving = true;
    const chosen = pickable().filter(i => picked.has(i.id));
    button.setAttribute("aria-busy", "true");
    update();
    try {
      if (await setVisibility(ctx, chosen, scope, true)) {
        selecting = false;
        picked.clear();
        if (grid.isConnected) paint();
      }
    } finally {
      button.removeAttribute("aria-busy");
      saving = false;
      update();
    }
  }
  const remove = btn("이 답변에서 삭제", e => submit("output", e.currentTarget),
    { kind: "small quiet danger", attrs: { "data-key": key("delete") } });
  const exclude = btn("동기화에서 제외", e => submit("source", e.currentTarget),
    { kind: "small", attrs: { "data-key": key("exclude") } });
  const bar = h("div", { class: "rp-pickbar", hidden: true },
    h("div", { class: "rp-pickrow" }, h("label", null, pickAll, "전체 선택"), total, remove, exclude),
    h("p", { class: "help" }, "동기화에서 제외하면 이 프로젝트의 모든 답변과 다음 동기화에 적용됩니다. 원본 파일은 유지됩니다."));
  function update() {
    const count = pickable().length;
    select.hidden = !count && !selecting;
    select.textContent = selecting ? "선택 취소" : "그림 선택";
    select.setAttribute("aria-pressed", String(selecting));
    select.disabled = saving;
    bar.hidden = !selecting;
    menu.hidden = selecting;
    if (docSelect) docSelect.disabled = saving;
    if (pageSelect) pageSelect.disabled = saving || pageSelect.options.length < 2;
    if (!selecting) return;
    pickAll.disabled = saving || !count;
    pickAll.checked = count > 0 && picked.size === count;
    pickAll.indeterminate = picked.size > 0 && picked.size < count;
    total.textContent = saving ? "처리 중…" : `${num(picked.size)} / ${num(count)}장 선택`;
    remove.disabled = exclude.disabled = saving || !picked.size;
    for (const input of grid.querySelectorAll(".rp-pick input")) {
      input.disabled = saving;
      input.checked = picked.has(input.value);
      input.closest("figure").classList.toggle("rp-chosen", input.checked);
    }
  }
  function choice(item) {
    const hidden = item.sensitive && !revealed.has(shownKey(entry, item));
    const input = h("input", { type: "checkbox", value: item.id, "data-key": key("pick-" + item.id),
      "aria-label": `${label(item) || placeWords(item) || item.id} 선택`, onchange: () => {
        if (input.checked) picked.add(item.id); else picked.delete(item.id);
        update();
      } });
    return h("figure", { class: "rp-item", role: "listitem" },
      h("label", { class: "rp-pick" }, input, h("span", { class: "rp-frame rp-r-std" },
        hidden ? h("span", { class: "rp-missing" }, icon("lock"), "민감 자료") : thumbImg(item, entryUrl))),
      caption(item));
  }

  let docSelect = null, pageSelect = null;
  const filters = mode === "pictures" && (() => {
    const docs = new Map();
    for (const item of all) if (!docs.has(docKey(item))) docs.set(docKey(item), item.doc?.name || docKey(item));
    docSelect = h("select", { class: "input rp-select", "data-key": `${entry.id}-rp-doc`,
      onchange: () => { docChoice = docSelect.value; pageChoice = ""; picked.clear(); pages(); paint(); } },
    h("option", { value: "" }, "모든 문서"), [...docs].map(([value, name]) => h("option", { value }, name)));
    pageSelect = h("select", { class: "input rp-select", "data-key": `${entry.id}-rp-page`,
      onchange: () => { pageChoice = pageSelect.value; picked.clear(); paint(); } });
    return h("div", { class: "rp-filters" },
      h("label", { class: "rp-filter" }, h("span", null, "문서"), docSelect),
      h("label", { class: "rp-filter" }, h("span", null, "쪽"), pageSelect));
  })();

  function pages() {
    if (!pageSelect) return;
    const found = [...new Set(all.filter((i) => !docChoice || docKey(i) === docChoice).map(where).filter(Boolean))]
      .sort((a, b) => (parseInt(a.replace(/\D+/g, ""), 10) || 0) - (parseInt(b.replace(/\D+/g, ""), 10) || 0));
    fill(pageSelect, h("option", { value: "" }, "모든 쪽"), found.map((p) => h("option", { value: p, selected: p === pageChoice }, p)));
    pageSelect.disabled = !found.length;
  }

  function paint() {
    const chosen = selecting ? pickable() : current();
    const shown = open || selecting ? chosen : chosen.slice(0, first);
    fill(grid, shown.length ? shown.map((item) => selecting ? choice(item) : item.kind === "table" ? tableCell(ctx, item) : pictureCell(ctx, item))
      : h("p", { class: "rp-none" }, "고른 조건에 맞는 그림이 없습니다."));
    const rest = chosen.length - first;
    more.hidden = selecting || rest <= 0;
    update();
    more.textContent = open ? "접기" : `더 보기 (${num(Math.max(0, rest))})`;
    more.setAttribute("aria-expanded", String(open));
  }

  const menu = iconButton("more", "관련 그림 · 표 메뉴", () => openMenu(menu, [
    { label: "모두 대시보드에 고정", icon: "pin", key: `${entry.id}-rp-pin-all`, onSelect: () => pin(ctx, null) },
    app.FEATURES?.wiki !== false && { label: "모두 위키에 넣기", icon: "book", key: `${entry.id}-rp-wiki-all`, onSelect: () => toWiki(ctx, null) },
  ].filter(Boolean)), { tip: "관련 그림 · 표 메뉴" });
  menu.setAttribute("aria-haspopup", "menu");
  menu.setAttribute("data-key", `${entry.id}-rp-menu`);

  const count = pictures(entry).length;
  const found = Number.isInteger(entry.related_found) && entry.related_found > count ? entry.related_found : null;
  pages();
  paint();
  return h("section", { class: `relpics rp-mode-${mode}`, "aria-labelledby": headId },
    h("div", { class: "rp-head" },
      h("h3", { class: "rp-title", id: headId }, "관련 그림 · 표"),
      found && h("span", { class: "rp-found" }, `그림 후보 ${num(found)}개 중 ${num(count)}개`),
      select, menu),
    mode === "pictures" && h("p", { class: "rp-lead", role: "status" }, `관련 그림 ${num(count)}개를 찾았습니다`),
    filters, bar, grid, h("div", { class: "rp-foot" }, more), undo);
}

// --- pictures inside the answer text ---------------------------------------------------------------

function inlineFigure(ctx, item, block) {
  const key = `${ctx.entry.id}-rpi-${item.id}`;
  const box = h(block ? "div" : "span", { class: block ? "relpic-inline relpic-block" : "relpic-inline" });
  const paint = (focus) => {
    const hidden = item.sensitive && !revealed.has(shownKey(ctx.entry, item));
    fill(box,
      hidden ? sensitiveBox(item, key, () => { revealed.add(shownKey(ctx.entry, item)); paint(true); }, "span")
        : h("button", { type: "button", class: "rp-thumb", "aria-haspopup": "dialog", "data-key": key,
          "aria-label": `${label(item) || placeWords(item) || "그림"} 크게 보기`, onclick: () => ctx.open(item) },
        h("span", { class: `rp-frame ${shape(item)}` }, thumbImg(item, ctx.entryUrl))),
      caption(item, "span"));
    if (focus) box.querySelector(".rp-thumb")?.focus({ preventScroll: true });
  };
  paint(false);
  return box;
}

// After the Markdown is drawn: each {{img:ID}} of a picture of this answer becomes the picture; any other is taken
// out. Text inside code is left as written. A paragraph that holds only markers becomes the pictures.
export function inline(container, app, cid, entry, entryUrl, open) {
  if (!container || !String(entry?.text || "").includes("{{")) return;
  const known = pictureMap(entry);
  const ctx = { app, cid, entry, entryUrl,
    open: open || ((item) => openViewer(app, cid, entry, entryUrl, pictures(entry).indexOf(item))) };
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => (node.parentElement?.closest("code, pre") || !node.data.includes("{{")
      ? NodeFilter.FILTER_SKIP : NodeFilter.FILTER_ACCEPT),
  });
  const found = [];
  while (walker.nextNode()) found.push(walker.currentNode);
  const find = () => new RegExp(MARKER.source, "gi");
  for (const node of found) {
    if (!container.contains(node)) continue;  // the answer is drawn before it is put in the page
    const parent = node.parentElement;
    const whole = parent && parent.tagName === "P" && parent !== container && !parent.children.length
      && !parent.textContent.replace(find(), "").trim();
    if (whole) {
      const figures = [...parent.textContent.matchAll(find())].map((m) => known.get(String(m[1]).toLowerCase()))
        .filter(Boolean).map((item) => inlineFigure(ctx, item, true));
      parent.replaceWith(...figures);
      continue;
    }
    const parts = [];
    let at = 0;
    for (const m of node.data.matchAll(find())) {
      parts.push(node.data.slice(at, m.index));
      const item = known.get(String(m[1]).toLowerCase());
      if (item) parts.push(inlineFigure(ctx, item, false));
      at = m.index + m[0].length;
    }
    if (!parts.length) continue;
    parts.push(node.data.slice(at));
    node.replaceWith(...parts.filter((p) => p !== ""));
  }
}

// --- actions ---------------------------------------------------------------------------------------

async function pin(ctx, ids) {
  try {
    const got = await ctx.app.api(`${ctx.entryUrl}/related/pin`, "POST", ids ? { ids } : {});
    const words = got.dashboard_title ? `‘${got.dashboard_title}’ 대시보드에 고정했습니다` : `대시보드에 고정했습니다: ${got.title}`;
    toast(words, { action: { label: "대시보드 열기",
      onclick: () => (got.dashboard && ctx.app.openDash ? ctx.app.openDash(got.dashboard) : ctx.app.go("dash")) } });
  } catch (error) {
    toast(error.message || String(error), { ms: 8000 });
  }
}

async function toWiki(ctx, ids) {
  try {
    const got = await ctx.app.api(`${ctx.entryUrl}/related/wiki`, "POST", ids ? { ids } : {});
    const words = `위키 문서 ‘${got.title}’에 넣었습니다` + (Number.isInteger(got.pictures) ? ` (그림 ${num(got.pictures)}장)` : "");
    toast(words, { action: typeof got.path === "string" && ctx.app.FEATURES?.wiki
      ? { label: "위키 열기", onclick: () => ctx.app.go("wiki", ctx.app.state.id, { rest: got.path.split("/") }) } : undefined });
  } catch (error) {
    toast(error.message || String(error), { ms: 8000 });
  }
}

const sameDoc = (a, b) => Array.isArray(a) ? a[0] === b[0] && a[1] === b[1] : !!a && a.source === b[0] && a.path === b[1];
const tenth = (n) => Math.round(n * 10) / 10;
const estimateOf = (n) => ({ pictures: n, tokens_in: [n * 1000, n * 1600], tokens_out: [n * 300, n * 900],
  minutes: [tenth((n * 10) / 2 / 60), tenth((n * 40) / 2 / 60)] });

// 이 그림 읽기: the one way a picture goes to a model, with the consent of 그림 읽기 for its document.
async function readPicture(app, item) {
  const base = `/api/projects/${enc(app.state.id)}/images`;
  try {
    const status = await app.api(`${base}/reading`);
    if (!status.support?.ok) {
      toast(status.support?.reason || "그림을 읽는 모델이 연결되어 있지 않습니다.", { ms: 8000 });
      return;
    }
    const doc = [item.doc.source, item.doc.path];
    const c = status.consent || {};
    if (c.excluded_sources?.includes(doc[0])) {
      toast("이 자료의 그림 읽기가 꺼져 있습니다. 자료 메뉴에서 먼저 켜세요.", { ms: 8000 });
      return;
    }
    const agreed = status.consent_current && (c.all || (c.sources || []).includes(doc[0]) || (c.docs || []).some((d) => sameDoc(d, doc)));
    if (!agreed) {
      const most = Number(status.limits?.per_doc) || 1;
      const yes = await consentDialog(status, { estimate: estimateOf(most),
        scope: `문서 «${item.doc.name || item.doc.path}»의 그림을 읽습니다 (이 그림부터, 문서당 최대 ${num(most)}장).` });
      if (!yes) return;
      await app.api(`${base}/reading`, "PUT", { doc, on: true, agree: true, connection: status.support.connection });
    }
    await app.api(`${base}/${enc(item.sha)}/again`, "POST", {});
    await app.api(`${base}/reading/now`, "POST", { shas: [item.sha] });
    toast("이 그림을 읽도록 했습니다. ‘작업’에서 진행을 볼 수 있습니다.", { ms: 8000 });
  } catch (error) {
    toast(error.message || String(error), { ms: 8000 });
  }
}

function openDocument(app, item) {
  const { source, path } = item.doc || {};
  if (!source || !path) return;
  if (app.FEATURES?.panel) files.openPanel({ source, path });
  else app.go("files", app.state.id, { source, path });
}

// --- the large view --------------------------------------------------------------------------------

export function openViewer(app, cid, entry, entryUrl, index = 0) {
  const list = pictures(entry);
  if (!list.length) return null;
  let state = { index: Math.max(0, Math.min(list.length - 1, Number(index) || 0)), count: list.length, zoom: 1, x: 0, y: 0 };
  let img = null, original = false, drag = null;

  const stage = h("div", { class: "rp-stage", tabindex: "0", role: "region", "data-key": "rp-stage",
    "aria-label": "그림. 확대한 뒤에는 끌거나 화살표로 옮깁니다" });
  const status = h("p", { class: "rp-status", role: "status" });
  const info = h("div", { class: "rp-info" });
  const counter = h("span", { class: "rp-count", "aria-live": "polite" });
  const zoomWord = h("span", { class: "rp-zoom" });
  const step = (key) => apply(viewerKey(state, key));
  const prev = iconButton("left", "이전 그림", () => step("ArrowLeft"), { tip: "이전 그림 (←)" });
  const next = iconButton("right", "다음 그림", () => step("ArrowRight"), { tip: "다음 그림 (→)" });
  prev.setAttribute("data-key", "rp-prev");
  next.setAttribute("data-key", "rp-next");
  const tools = h("div", { class: "rp-tools" }, prev, counter, next, h("span", { class: "rp-gap" }),
    btn("−", () => step("-"), { kind: "quiet small", attrs: { "aria-label": "축소", "data-tip": "축소 (-)", "data-key": "rp-zoom-out" } }),
    zoomWord,
    btn("+", () => step("+"), { kind: "quiet small", attrs: { "aria-label": "확대", "data-tip": "확대 (+)", "data-key": "rp-zoom-in" } }),
    btn("맞춤", () => step("0"), { kind: "quiet small", attrs: { "data-tip": "화면에 맞춤 (0)", "data-key": "rp-zoom-fit" } }));
  const actions = h("div", { class: "rp-actions" });
  const dialog = openDialog({ title: "관련 그림", wide: true, cls: "rp-viewer", body: [tools, stage, status, info, actions],
    footer: btn("닫기", () => dialog.close(), { attrs: { "data-key": "rp-close" } }),
    onClose: () => { watch?.disconnect(); } });
  const titleNode = dialog.form.querySelector("#dlg-title");

  const item = () => list[state.index];

  function fit() {
    if (!img) return;
    const one = item();
    const wide = img.naturalWidth || size(one).w, high = img.naturalHeight || size(one).h;
    const room = Math.max(80, stage.clientWidth - 16), roomHigh = Math.max(80, stage.clientHeight - 16);
    const scale = Math.min(room / wide, roomHigh / high, original ? 1 : 4) * state.zoom;
    img.width = Math.max(1, Math.round(wide * scale));
    img.height = Math.max(1, Math.round(high * scale));
    stage.classList.toggle("zoomed", state.zoom > 1);
    const cx = Math.max(0, (stage.scrollWidth - stage.clientWidth) / 2), cy = Math.max(0, (stage.scrollHeight - stage.clientHeight) / 2);
    state = { ...state, x: Math.max(-cx, Math.min(cx, state.x)), y: Math.max(-cy, Math.min(cy, state.y)) };
    stage.scrollLeft = cx + state.x;
    stage.scrollTop = cy + state.y;
    zoomWord.textContent = `${Math.round(state.zoom * 100)}%`;
  }

  function show(focus) {
    const one = item();
    original = false;
    img = null;
    titleNode.textContent = label(one) || placeWords(one) || "관련 그림";
    counter.textContent = `${num(state.index + 1)} / ${num(list.length)}`;
    prev.disabled = state.index === 0;
    next.disabled = state.index === list.length - 1;
    status.textContent = "";
    const hidden = one.sensitive && !revealed.has(shownKey(entry, one));
    if (hidden) {
      fill(stage, sensitiveBox(one, `rp-view-${one.id}`, () => { revealed.add(shownKey(entry, one)); show(true); }));
    } else {
      img = h("img", { class: "rp-big", alt: one.alt || label(one) || "문서 속 그림", draggable: "false",
        width: String(size(one).w), height: String(size(one).h), src: thumbUrl(entryUrl, one.id) });
      img.addEventListener("load", fit);
      img.addEventListener("error", () => { if (!original) { img = null; fill(stage, missing()); } });
      fill(stage, img);
      fit();
    }
    fill(info, caption(one, "p"),
      h("p", { class: "rp-path" }, h("bdi", { dir: "ltr" }, `${one.doc?.source || ""}/${one.doc?.path || ""}`)));
    fill(actions,
      one.original && !hidden && btn("원본 보기", (e) => loadOriginal(e.currentTarget), { kind: "small", glyph: "full",
        attrs: { "data-key": "rp-original" } }),
      btn("원본 문서 열기", () => { dialog.close(); openDocument(app, one); }, { kind: "quiet small", glyph: "doc",
        attrs: { "data-key": "rp-open-doc" } }),
      btn("경로 복사", () => copyText(`${one.doc?.source}/${one.doc?.path}${where(one) ? ` · ${where(one)}` : ""}`, null, "경로를 복사했습니다"),
        { kind: "quiet small", glyph: "copy", attrs: { "data-key": "rp-copy-path" } }),
      typeof one.sha === "string" && /^[0-9a-f]{64}$/.test(one.sha) && btn("이 그림 읽기", () => { dialog.close(); readPicture(app, one); },
        { kind: "quiet small", glyph: "eye", attrs: { "data-key": "rp-read" } }),
      !entry.board && btn("이 답변에서 삭제", () => {
        dialog.close();
        setVisibility({ app, cid, entryUrl, entry }, one, "output", true);
      }, { kind: "quiet small danger", attrs: { "data-key": "rp-view-delete" } }),
      !entry.board && btn("동기화에서 제외", () => {
        dialog.close();
        setVisibility({ app, cid, entryUrl, entry }, one, "source", true);
      }, { kind: "quiet small", attrs: { "data-key": "rp-view-exclude" } }),
      !entry.board && btn("대시보드에 고정", (e) => busy(e.currentTarget, () => pin({ app, entryUrl }, [one.id])),
        { kind: "quiet small", glyph: "pin", attrs: { "data-key": "rp-pin" } }),
      app.FEATURES?.wiki !== false && btn("위키에 넣기", (e) => busy(e.currentTarget, () => toWiki({ app, entryUrl }, [one.id])),
        { kind: "quiet small", glyph: "book", attrs: { "data-key": "rp-wiki" } }));
    if (focus) (stage.querySelector("button") || stage).focus({ preventScroll: true });
  }

  // The original only on this click: an <img> says nothing about why it failed, so a failure is asked once more as JSON.
  function loadOriginal(button) {
    const one = item();
    if (!img || !one.original) return;
    const address = `${entryUrl}/related/${enc(one.id)}/original`;
    original = true;
    button.disabled = true;
    status.textContent = "원본을 불러오는 중…";
    const shown = img;
    shown.addEventListener("load", () => { if (img === shown) { status.textContent = "원본을 보고 있습니다."; fit(); } }, { once: true });
    shown.addEventListener("error", async () => {
      if (img !== shown) return;
      original = false;
      shown.src = thumbUrl(entryUrl, one.id);
      const why = await app.api(address).then(() => null, (error) => error);
      if (img !== shown) return;
      status.textContent = why?.code === "no_original" ? "원본을 보관하지 않아 작은 그림만 있습니다."
        : why?.message || "원본을 불러오지 못했습니다.";
    }, { once: true });
    shown.src = address;
  }

  function apply({ state: next, action }) {
    if (action === "close") { dialog.close(); return; }
    if (action !== "render") return;
    const turned = next.index !== state.index;
    state = next;
    if (turned) show(false);
    else fit();
  }

  dialog.form.addEventListener("keydown", (e) => {
    if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest?.("select, input, textarea")) return;
    const key = e.key;
    if (!["Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "+", "=", "-", "0"].includes(key)) return;
    e.preventDefault();
    e.stopPropagation();
    apply(viewerKey(state, key));
  });
  stage.addEventListener("wheel", (e) => {
    if (!img) return;
    e.preventDefault();
    step(e.deltaY < 0 ? "+" : "-");
  }, { passive: false });
  stage.addEventListener("scroll", () => {
    const cx = Math.max(0, (stage.scrollWidth - stage.clientWidth) / 2), cy = Math.max(0, (stage.scrollHeight - stage.clientHeight) / 2);
    state = { ...state, x: stage.scrollLeft - cx, y: stage.scrollTop - cy };
  });
  stage.addEventListener("pointerdown", (e) => {
    if (state.zoom <= 1 || e.button !== 0 || e.target.closest("button")) return;
    e.preventDefault();
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, left: stage.scrollLeft, top: stage.scrollTop };
    stage.setPointerCapture(e.pointerId);
    stage.classList.add("dragging");
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    stage.scrollLeft = drag.left - (e.clientX - drag.x);
    stage.scrollTop = drag.top - (e.clientY - drag.y);
  });
  const stop = () => { drag = null; stage.classList.remove("dragging"); };
  stage.addEventListener("pointerup", stop);
  stage.addEventListener("pointercancel", stop);
  stage.addEventListener("lostpointercapture", stop);
  const watch = typeof ResizeObserver === "function" ? new ResizeObserver(() => fit()) : null;
  watch?.observe(stage);

  show(false);
  stage.focus({ preventScroll: true });
  return dialog;
}

// --- a 대시보드 card of pictures -----------------------------------------------------------------------

export function boardBody(app, card) {
  const list = (Array.isArray(card.items) ? card.items : []).filter((i) => i && typeof i.id === "string");
  if (!list.length || !card.from?.chat || !card.from?.entry) return h("p", { class: "board-wait" }, "그림이 없습니다.");
  const cid = card.from.chat;
  const entry = { id: card.from.entry, related: list, board: true };
  const entryUrl = `/api/projects/${enc(app.state.id)}/chats/${enc(cid)}/entries/${enc(card.from.entry)}`;
  const ctx = { app, cid, entry, entryUrl, open: (item) => openViewer(app, cid, entry, entryUrl, pictures(entry).indexOf(item)) };
  const shown = list.filter((i) => i.kind !== "table");
  const tables = list.filter((i) => i.kind === "table");
  return h("div", { class: "rp-board" },
    shown.length > 0 && h("div", { class: "rp-grid rp-board-grid", role: "list", "aria-label": `관련 그림: ${card.title}` },
      shown.map((item) => pictureCell(ctx, item))),
    tables.length > 0 && h("ul", { class: "rp-board-tables" }, tables.map((item) =>
      h("li", null, icon("table"), h("span", null, `표 · ${label(item) || item.doc?.name || ""}`),
        placeWords(item) && h("span", { class: "rp-place" }, ` — ${placeWords(item)}`)))));
}
