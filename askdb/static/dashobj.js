// 답의 대상 고정 (contract "Objects of an answer"): a pin button on each table, chart, number, diagram, code block,
// picture and app of a stored answer, the pinned state of a conversation, one picker for one or several objects, and a
// multi-select mode of an answer. The page only names an object; the server reads it from the stored answer. No SQL
// is read or sent from here.
//
// fnv() and objectKey() come first and touch no DOM: a test cuts them out of this file and runs them alone.

// FNV-1a 32-bit over the UTF-8 bytes of `text`, 8 lower-case hex digits (dash_objects.fnv on the server). The
// encoding is written out so that every engine gives the same bytes; a lone surrogate is U+FFFD.
export function fnv(text) {
  let hash = 0x811c9dc5;
  const feed = (byte) => { hash = Math.imul(hash ^ byte, 0x01000193) >>> 0; };
  const source = String(text);
  for (let i = 0; i < source.length; i++) {
    let code = source.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < source.length) {
      const low = source.charCodeAt(i + 1);
      if (low >= 0xdc00 && low <= 0xdfff) {
        code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
        i++;
      }
    }
    if (code >= 0xd800 && code <= 0xdfff) code = 0xfffd;
    if (code < 0x80) {
      feed(code);
    } else if (code < 0x800) {
      feed(0xc0 | (code >> 6));
      feed(0x80 | (code & 63));
    } else if (code < 0x10000) {
      feed(0xe0 | (code >> 12));
      feed(0x80 | ((code >> 6) & 63));
      feed(0x80 | (code & 63));
    } else {
      feed(0xf0 | (code >> 18));
      feed(0x80 | ((code >> 12) & 63));
      feed(0x80 | ((code >> 6) & 63));
      feed(0x80 | (code & 63));
    }
  }
  return hash.toString(16).padStart(8, "0");
}

// The key a card remembers its object by (`from.object`): table chart number answer, mdtable:n svg:n html:n image:n,
// code:<fnv> diagram:<fnv>.
export function objectKey(obj) {
  switch (obj.kind) {
    case "mdtable": case "svg": case "html": case "image": case "figure": return `${obj.kind}:${obj.n}`;
    case "code": case "diagram": return `${obj.kind}:${fnv(obj.text)}`;
    default: return obj.kind;
  }
}

import { h, btn, iconButton, busy, openDialog, toast, num } from "./ui.js";
import { app } from "./app.js";
import { viewsOf, pinnable, numberPicker, numberColumns } from "./dashpick.js";

const LABEL = {
  table: "표를 대시보드에 고정", mdtable: "표를 대시보드에 고정", chart: "차트를 대시보드에 고정", number: "숫자를 대시보드에 고정",
  diagram: "다이어그램을 대시보드에 고정", code: "코드를 대시보드에 고정", svg: "그림을 대시보드에 고정", image: "그림을 대시보드에 고정",
  html: "웹 앱을 대시보드에 고정", answer: "답 전체를 대시보드에 고정", figure: "그림을 대시보드에 고정",
};
const NOUN = { table: "표", mdtable: "표", chart: "차트", number: "숫자", diagram: "다이어그램", code: "코드", svg: "그림", image: "그림",
  html: "웹 앱", answer: "답 전체", figure: "그림" };
const SQL_KINDS = ["table", "chart", "number"];
const MAX_OBJECTS = 24;
const FRESH = 20000;  // ms a list of pins is trusted

const openDash = (id) => (app.openDash ? app.openDash(id) : app.go("dash"));

// --- what is pinned of a conversation --------------------------------------------------------------------------

const pinned = new Map();  // conversation id -> {pins, at}
const flights = new Map();
const records = new Set();
const byEntry = new WeakMap();
let lastChat = null;

export function loadPinned(cid, force = false) {
  const held = pinned.get(cid);
  if (!force && held && Date.now() - held.at < FRESH) return Promise.resolve(held.pins);
  if (flights.has(cid)) return force ? flights.get(cid).then(() => loadPinned(cid, true)) : flights.get(cid);
  const job = app.api(`${app.base()}/dash/pinned?chat=${encodeURIComponent(cid)}`)
    .then((got) => {
      const pins = Array.isArray(got.pins) ? got.pins : [];
      pinned.set(cid, { pins, at: Date.now() });
      return pins;
    })
    .catch(() => held?.pins || [])
    .finally(() => flights.delete(cid));
  flights.set(cid, job);
  return job;
}

const pinsOf = (cid, entryId, key) => (pinned.get(cid)?.pins || []).filter((p) => p.entry === entryId && p.object === key);

function paintItem(item) {
  const { rec, key } = item;
  const last = pinsOf(rec.cid, rec.entry.id, key).at(-1);
  item.chip.hidden = !last;
  item.box.classList.toggle("on", !!last);
  if (!last) return;
  const name = last.dashboard_title || "대시보드";
  item.chip.setAttribute("aria-label", `고정됨: ${name} 대시보드 보기`);
  item.chip.setAttribute("data-tip", `고정됨 · ${name} 대시보드 보기`);
  item.chip.dataset.dash = last.dashboard;
}

function repaint(cid) {
  for (const rec of [...records]) {
    if (rec.cid !== cid) continue;
    if (rec.root?.isConnected) rec.seen = true;
    else if (rec.seen) { records.delete(rec); continue; }
    [...rec.items, ...rec.extras].forEach(paintItem);
  }
}

function ensure(cid) {
  const fresh = cid !== lastChat;
  lastChat = cid;
  loadPinned(cid, fresh).then(() => repaint(cid));
}

// --- the pin button of one object ---------------------------------------------------------------------------------

function allowed(rec, obj) {
  const { entry } = rec;
  if (entry.error) return false;
  switch (obj.kind) {
    case "table": case "chart": return pinnable(entry);
    case "number": return pinnable(entry) && numberColumns(entry.result).length > 0;
    case "answer": return pinnable(entry) || !!entry.text;
    case "code": case "diagram": return !!String(obj.text || "").trim();
    default: return true;
  }
}

// -> the box (chip + pin button + select box) of one object, not yet in the page. `foot`: the big button of the answer's foot.
function makeButton(rec, obj, { foot = false, onclick } = {}) {
  const key = objectKey(obj), id = rec.entry.id;
  const label = LABEL[obj.kind];
  const open = onclick || (() => openPicker({ cid: rec.cid, entry: rec.entry, objects: [obj] }));
  const attrs = { "data-key": foot ? `${id}-pin` : `${id}-pin-${key}`, "aria-label": label, "data-tip": label };
  let pin;
  if (foot) {
    pin = btn(h("span", { class: "btn-lbl" }, "대시보드에 고정"), open, { kind: "quiet small obj-pin", glyph: "pin", attrs });
  } else {
    pin = iconButton("pin", label, open, { cls: "small obj-pin" });
    pin.setAttribute("data-key", attrs["data-key"]);
  }
  const chip = btn(h("span", { class: "btn-lbl" }, "고정됨"), (e) => openDash(e.currentTarget.dataset.dash),
    { kind: "quiet small obj-chip", glyph: "tick", attrs: { hidden: true, "data-key": `${id}-pinned-${key}`, "aria-label": "고정됨: 대시보드 보기",
      "data-tip": "고정됨 · 대시보드 보기" } });
  const box = h("span", { class: foot ? "obj-pin-box foot" : "obj-pin-box" }, chip, pin);
  const item = { rec, obj, key, box, chip, pin, check: null };
  if (!foot) {
    const nth = rec.items.filter((i) => NOUN[i.obj.kind] === NOUN[obj.kind]).length + 1;
    item.check = h("input", { type: "checkbox", class: "obj-pick", hidden: !rec.picking, "data-key": `${id}-pick-${key}`,
      "aria-label": `${NOUN[obj.kind]}${nth > 1 ? ` ${nth}` : ""} 고르기`, onchange: () => countPicked(rec) });
    box.prepend(item.check);
    rec.items.push(item);
  } else {
    rec.extras.push(item);
  }
  paintItem(item);
  return box;
}

// Puts the box in `host` (a selector inside `node`: its own bar) or over a corner of `node`.
function adopt(node, box, host) {
  node.classList.add("pinnable");
  const bar = host ? node.querySelector(host) : null;
  if (bar) box.classList.add("in");
  else box.classList.add("float");
  (bar || node).append(box);
  return node;
}

// The scope of one stored answer, made by entryNode() before it builds the answer.
//   mark(node, obj, host?)  a pin box on `node`      button(obj)  the box alone (for a table's own foot)
//   attach(root)            the answer's element      foot()       the 여러 개 고르기 toggle (2+ objects)
//   answerButton(onclick)   the foot button of the whole answer
export function scope(cid, entry) {
  for (const old of [...records]) if (old.cid === cid && old.entry.id === entry.id) records.delete(old);
  const rec = { cid, entry, items: [], extras: [], root: null, picking: false, bar: null, count: null, go: null, toggle: null, seen: false };
  records.add(rec);
  byEntry.set(entry, rec);
  if (!entry.error) ensure(cid);
  return {
    mark: (node, obj, host) => (allowed(rec, obj) ? adopt(node, makeButton(rec, obj), host) : node),
    button: (obj) => (allowed(rec, obj) ? makeButton(rec, obj) : null),
    attach: (root) => { rec.root = root; },
    // A table that holds its box in its own foot (dataTable's `actions`): only the node is marked.
    own: (node, box) => {
      if (!box) return node;
      node.classList.add("pinnable");
      box.classList.add("in");
      return node;
    },
    answerButton(onclick) {
      const obj = { kind: "answer" };
      return allowed(rec, obj) ? makeButton(rec, obj, { foot: true, onclick }) : null;
    },
    foot: () => (rec.items.length >= 2 ? pickToggle(rec) : null),
  };
}

// A picture of a show group (show.js): the same pin box, with the picture's bytes fetched when it is pinned.
export function markImage(entry, item, figure, src) {
  const rec = byEntry.get(entry);
  if (!rec) return figure;
  const all = (entry.shows || []).flatMap((group) => group.items || []).filter((i) => i?.kind === "image");
  const n = all.indexOf(item);
  if (n < 0 || !allowed(rec, { kind: "image" })) return figure;
  const obj = {
    kind: "image", n,
    async prepare() {
      const response = await fetch(src);
      if (!response.ok) throw new Error("그림을 읽지 못했습니다. 파일이 바뀌었을 수 있습니다.");
      return (await app.api(`${app.base()}/dash/assets`, "POST", await response.blob())).asset;
    },
  };
  return adopt(figure, makeButton(rec, obj), ".show-cap");
}

// --- many objects of one answer ---------------------------------------------------------------------------------

function pickToggle(rec) {
  const label = "여러 개 고르기";
  rec.toggle = btn(h("span", { class: "btn-lbl" }, label), () => setPicking(rec, !rec.picking),
    { kind: "quiet small", glyph: "check", attrs: { "aria-pressed": String(rec.picking), "data-key": `${rec.entry.id}-pickmode`,
      "aria-label": label, "data-tip": label } });
  return rec.toggle;
}

const chosen = (rec) => rec.items.filter((i) => i.check.checked);

function countPicked(rec) {
  const n = chosen(rec).length;
  if (rec.count) rec.count.textContent = `${num(n)}개 고름`;
  if (rec.go) rec.go.disabled = n === 0;
}

function setPicking(rec, on) {
  if (on === rec.picking) return;
  rec.picking = on;
  rec.root?.classList.toggle("picking", on);
  rec.toggle?.setAttribute("aria-pressed", String(on));
  for (const item of rec.items) {
    item.check.hidden = !on;
    if (!on) item.check.checked = false;
  }
  if (!on) {
    rec.bar?.remove();
    rec.bar = null;
    document.removeEventListener("keydown", rec.esc);
    return;
  }
  rec.count = h("span", { class: "pick-count", role: "status", "aria-live": "polite" }, "0개 고름");
  rec.go = btn("대시보드에 고정", () => {
    const objects = chosen(rec).map((i) => i.obj);
    if (objects.length) openPicker({ cid: rec.cid, entry: rec.entry, objects, onDone: () => setPicking(rec, false) });
  }, { kind: "primary small", glyph: "pin", attrs: { disabled: true, "data-key": `${rec.entry.id}-pick-go` } });
  const cancel = btn("취소", () => { setPicking(rec, false); rec.toggle?.focus(); }, { kind: "quiet small", attrs: { "data-key": `${rec.entry.id}-pick-cancel` } });
  rec.bar = h("div", { class: "pick-bar", role: "group", "aria-label": "고른 대상" }, rec.count, rec.go, cancel);
  rec.root?.append(rec.bar);
  rec.esc = (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || document.getElementById("dlg")?.open) return;
    if (!rec.root?.isConnected) { setPicking(rec, false); return; }
    setPicking(rec, false);
    rec.toggle?.focus();
  };
  document.addEventListener("keydown", rec.esc);
  rec.items[0]?.check.focus({ preventScroll: true });
}

// --- the picker ---------------------------------------------------------------------------------------------------

const NEW = "__new";
let lastDashboard = null;  // for this page's life only

const payloadOf = (obj, view, numbers) => {
  const out = { kind: obj.kind };
  for (const name of ["n", "text", "asset"]) if (obj[name] !== undefined && obj[name] !== null) out[name] = obj[name];
  if (obj.kind === "answer" && view) out.view = view;
  if (obj.kind === "number" || out.view === "number") Object.assign(out, numbers.fields());
  return out;
};

// objects: [{kind, n?, text?, prepare?}]. One object gets a name field; an answer with a result gets a view.
export function openPicker({ cid, entry, objects, onDone }) {
  const base = `${app.base()}/dash`;
  const single = objects.length === 1;
  const sqlish = objects.some((o) => SQL_KINDS.includes(o.kind) || (o.kind === "answer" && pinnable(entry)));
  const old = objects.map((obj) => [obj, pinsOf(cid, entry.id, objectKey(obj)).at(-1)]).filter(([, pin]) => pin);
  let dashboards = [], created = null;
  const replaced = new Set();

  const target = h("select", { class: "input", id: "op-dash", "aria-label": "대시보드" });
  const fresh = h("div", { class: "op-new", hidden: true });
  const title = h("input", { type: "text", class: "input", id: "op-new-title", maxlength: "120", autocomplete: "off", "aria-label": "새 대시보드 이름" });
  const folder = h("select", { class: "input", id: "op-new-folder", "aria-label": "폴더" }, h("option", { value: "" }, "(맨 위)"));
  fresh.append(h("div", { class: "field" }, h("label", { for: "op-new-title" }, "이름"), title),
    h("div", { class: "field" }, h("label", { for: "op-new-folder" }, "폴더"), folder));
  const name = h("input", { type: "text", class: "input", id: "op-name", maxlength: "80", autocomplete: "off",
    placeholder: "비우면 내용으로 정합니다", "aria-label": "카드 이름" });

  const pickView = single && objects[0].kind === "answer" && pinnable(entry) ? viewsOf(entry) : null;
  const views = pickView && h("fieldset", { class: "dp-views op-views" }, h("legend", null, "보기"),
    pickView.views.map(([value, text]) => h("label", { class: "check" },
      h("input", { type: "radio", name: "op-view", value, checked: value === pickView.first }), text)));

  const numbers = numberPicker(views, objects.some((o) => o.kind === "number"));
  numbers.set(entry);
  const keep = !sqlish ? null : h("input", { type: "checkbox", id: "op-keep", "data-key": "op-keep", "aria-describedby": "op-keep-help" });
  const keepField = !keep ? null : h("div", { class: "field op-keep" },
    h("label", { class: "check" }, keep, h("span", null, "지금 결과도 카드에 저장")),
    h("p", { class: "help", id: "op-keep-help" },
      "표의 행(최대 200행, 민감한 열은 가림)이 대시보드 파일에 적힙니다. 파일을 공유하거나 내보내면 이 값도 함께 갑니다. 저장하지 않으면 카드는 자료로 다시 계산합니다."));

  const again = !old.length ? null : h("fieldset", { class: "op-again" }, h("legend", null, "이미 고정한 대상입니다"),
    h("label", { class: "check" }, h("input", { type: "radio", name: "op-again", value: "replace", checked: single }),
      `이미 고정한 카드 바꾸기 (${[...new Set(old.map(([, p]) => p.dashboard_title || "대시보드"))].join(", ")})`),
    h("label", { class: "check" }, h("input", { type: "radio", name: "op-again", value: "add", checked: !single }),
      "새 카드로 하나 더 추가"));
  const replacing = () => !!again && again.querySelector("input:checked")?.value === "replace";

  const sync = () => {
    const into = replacing() && single;
    target.disabled = into;
    fresh.hidden = into || target.value !== NEW;
  };
  target.addEventListener("change", () => { sync(); if (!fresh.hidden) title.focus(); });
  again?.addEventListener("change", sync);

  const submit = h("button", { type: "submit", class: "btn primary", disabled: true }, "고정");
  const dialog = openDialog({
    title: single ? "대시보드에 고정" : `${num(objects.length)}개를 대시보드에 고정`,
    body: [h("div", { class: "field" }, h("label", { for: "op-dash" }, "대시보드"), target), fresh, views, numbers.node,
      single && h("div", { class: "field" }, h("label", { for: "op-name" }, "카드 이름"), name),
      keepField, again || null,
      h("p", { class: "help" }, sqlish ? `카드는 자료가 바뀌면 다시 계산합니다(행 ${num(500)}개까지). AI는 부르지 않습니다.`
        : "고정한 카드는 대시보드 파일에 저장됩니다. 내용은 그대로 복사하고, 민감한 값은 가립니다.")],
    footer: [btn("취소", () => dialog.close()), submit],
    onSubmit: () => busy(submit, run),
  });

  async function run() {
    dialog.setError(null);
    if (objects.length > MAX_OBJECTS) { dialog.setError(new Error(`한 번에 ${MAX_OBJECTS}개까지 고정할 수 있습니다.`)); return; }
    if (!numbers.valid()) return;
    const wantKeep = !!keep?.checked;
    const view = views?.querySelector("input:checked")?.value;
    const label = single ? name.value.trim() : "";
    const swap = replacing() ? old.filter(([obj]) => !replaced.has(obj)) : [];
    const swapped = new Set(replacing() ? old.map(([obj]) => obj) : []);
    const adds = objects.filter((obj) => !swapped.has(obj));
    let last = null;
    try {
      for (const obj of objects) if (obj.prepare && !obj.asset && (swapped.has(obj) || adds.includes(obj))) obj.asset = await obj.prepare();
      for (const [obj, pin] of swap) {
        const item = { ...payloadOf(obj, view, numbers), ...(label ? { title: label } : {}) };
        await app.api(`${base}/b/${encodeURIComponent(pin.dashboard)}/objects`, "POST",
          { chat: cid, entry: entry.id, objects: [item], keep: wantKeep, replace: pin.card });
        replaced.add(obj);
        last = pin.dashboard;
      }
      if (adds.length) {
        let into = target.value;
        if (into === NEW) {
          const heading = title.value.trim();
          if (!heading) { dialog.setError(new Error("새 대시보드의 이름을 적어 주세요.")); title.focus(); return; }
          if (!created) created = await app.api(`${base}/new`, "POST", { title: heading, folder: folder.value, template: "blank" });
          into = created.id;
        }
        const list = adds.map((obj) => ({ ...payloadOf(obj, view, numbers), ...(label ? { title: label } : {}) }));
        await app.api(`${base}/b/${encodeURIComponent(into)}/objects`, "POST",
          { chat: cid, entry: entry.id, objects: list, keep: wantKeep });
        lastDashboard = into;
        last = into;
      }
    } catch (failure) {
      if (created && target.value === NEW) useCreated();
      if (failure.code === "needs_keep" && keep) {
        keep.checked = true;
        keep.focus();
      }
      dialog.setError(failure);
      return;
    }
    await loadPinned(cid, true);
    repaint(cid);
    dialog.close();
    toast("대시보드에 고정했습니다", { action: { label: "대시보드 보기", onclick: () => openDash(last) } });
    onDone?.();
  }

  // A dashboard made by a press that then failed is used by the next press, never made twice.
  function useCreated() {
    const heading = title.value.trim();
    target.append(h("option", { value: created.id }, created.path.replace(/\.dash\.json$/, "") || heading));
    target.value = created.id;
    sync();
  }

  app.api(base).then((tree) => {
    dashboards = (tree.dashboards || []).filter((d) => d.id);
    target.replaceChildren(...dashboards.map((d) => h("option", { value: d.id }, d.path.replace(/\.dash\.json$/, ""))),
      h("option", { value: NEW }, "새 대시보드 만들기…"));
    target.value = dashboards.some((d) => d.id === lastDashboard) ? lastDashboard : dashboards.length ? dashboards[0].id : NEW;
    folder.append(...(tree.folders || []).map((f) => h("option", { value: f.path }, f.path)));
    submit.disabled = false;
    sync();
  }).catch((failure) => dialog.setError(failure));
}
