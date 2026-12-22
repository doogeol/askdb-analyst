// 대시보드 카드의 종류 (design-dashboard-tree §4.1): a registry of `type -> what the card shows (body) and how it is
// made or changed (edit)`. board.js draws the frame (title, state, menu); this file draws what is inside.
// A type this version does not know gets the placeholder, and the file keeps the card as it was. Everything
// from the server reaches the page as text nodes or attributes; none of the SQL is ever here.
import { h, btn, icon, dataTable, codeBlock, openDialog, busy, num as safeNum } from "./ui.js";
import { numberColumns } from "./dashpick.js";
import { renderText } from "./markdown.js";
import { diagramNode } from "./wikidiagram.js";
import { checkIn } from "./tableqa.js";
import { mindmapNode } from "./mindmap.js";
import * as relpics from "./relpics.js";
import * as keywords from "./keywords.js";

const registry = new Map();

// spec: {label, glyph, body(card, env) -> Node, edit?(card | null, env) -> Promise<op fields | null>, titled?}
//   `edit(null, env)` makes a new card, `edit(card, env)` changes one. The op is {op: "text", text, ...}; the
//   caller adds `id` for a change. `titled`: the card has a name of its own (the 이름 바꾸기 of its menu).
export function register(type, spec) {
  registry.set(type, spec);
}

export const known = (type) => registry.has(type);
export const specOf = (type) => registry.get(type) || UNKNOWN;
export const labelOf = (type) => specOf(type).label;
export const types = () => [...registry.keys()];

export const SOON = "앱 실행은 곧 지원됩니다.";
const UNKNOWN = {
  label: "알 수 없는 카드", glyph: "warn",
  body: () => h("p", { class: "dc-wait" }, icon("warn"), "이 버전에서 볼 수 없는 카드입니다."),
};

export const nameOf = (card) => (specOf(card.type).titled ? card.title : null) || labelOf(card.type);

// --- helpers --------------------------------------------------------------------------------------------

const widths = new ResizeObserver((entries) => {
  for (const { target } of entries) {
    const box = specs.has(target) ? target : target.querySelector(":scope > .figure > .chart");
    if (box) drawChart(box);
  }
});
const specs = new WeakMap();

function drawChart(box) {
  const width = Math.round(box.clientWidth);
  if (!width) return;
  const spec = specs.get(box);
  const body = box.closest(".dc-card.t-query > .dc-body");
  // Grid rows have a fixed height. Leave space for the table toggle, caption and legend.
  // Stacked cards on a phone grow with their content, so keep the plot's natural aspect.
  if (body && !box.dataset.width) widths.observe(body);
  const fixed = body && getComputedStyle(body).overflowY === "auto";
  const extra = 36 + (spec.title ? 28 : 0) + (spec.series?.length > 1 ? 26 : 0);
  const maxHeight = fixed ? Math.max(160, body.clientHeight - extra) : undefined;
  if (box.dataset.width === String(width) && box.dataset.room === String(maxHeight || 0)) return;
  const focus = box.contains(document.activeElement)
    ? (document.activeElement.matches(".ch-tablebtn") ? ".ch-tablebtn" : ".ch-svg") : null;
  box.dataset.width = String(width);
  box.dataset.room = String(maxHeight || 0);
  box.textContent = "";
  try {
    window.drawChart(box, document.getElementById("tip"), spec, { maxHeight });
    if (focus) box.querySelector(focus)?.focus({ preventScroll: true });
  } catch (failure) {
    console.error(failure);
    box.textContent = "차트를 그릴 수 없습니다.";
  }
}

const simpleTable = (align, columns, rows) => {
  const side = (i) => (align[i] === "right" ? "n" : "wrap");
  const card = h("div", { class: "card tablecard" },
    h("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표" }, h("table", null,
      h("thead", null, h("tr", null, columns.map((cell, i) => h("th", { scope: "col", class: side(i) }, cell)))),
      h("tbody", null, rows.map((cells) => h("tr", null, cells.map((cell, i) => h("td", { class: side(i) }, cell))))))));
  checkIn(card);   // the layout gate (tableqa.js)
  return card;
};

// What a block shows first instead of its code; the code is one press away (코드 보기), never the default view.
function folded(first, code, lang) {
  const source = codeBlock(code, { lang });
  source.hidden = true;
  const toggle = btn("코드 보기", () => {
    source.hidden = !source.hidden;
    toggle.setAttribute("aria-expanded", String(!source.hidden));
    toggle.textContent = source.hidden ? "코드 보기" : "코드 닫기";
  }, { kind: "quiet small", attrs: { "aria-expanded": "false" } });
  return h("div", { class: "dc-folded" }, first, h("div", { class: "dc-folded-foot" }, toggle), source);
}

const APP_IN_TEXT = "웹 앱 · 글 카드에서는 실행하지 않습니다. 답에서 이 앱을 대시보드에 고정하면 실행할 수 있습니다.";

// Markdown of a text card or of an embedded page: no wiki links, no scripts; a diagram fence is drawn, an SVG fence is a
// picture (an <img>: no script, nothing fetched) and a web app a line that says so, each with its code behind 코드 보기.
// `code`: a pinned code block, which is code (shown as it is).
export function markdown(env, text, { code = false } = {}) {
  const { app } = env;
  const ctx = {
    codeBlock: (source, { lang } = {}) => codeBlock(source, { lang }),
    htmlPreview: (source) => (code ? codeBlock(source, { lang: "html" })
      : folded(h("p", { class: "dc-wait" }, icon("window"), APP_IN_TEXT), source, "html")),
    svgPreview: (source) => (code ? null : folded(h("img", { class: "dc-image", alt: "SVG 그림", loading: "lazy",
      src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(source)}` }), source, "svg")),
    deck: (source) => codeBlock(source),
    diagram: (code, lang) => diagramNode(app, code, false, lang),
    mindmap: (code) => mindmapNode(app, code, {}),
    table: simpleTable,
    openExternal: (url) => app.openExternal(url),
  };
  const md = h("div", { class: "md" }, renderText(text, ctx));
  checkIn(md);   // arrows at a line start (tableqa.js)
  return md;
}

const area = (id, rows, max, value = "") => {
  const field = h("textarea", { class: "input", id, rows: String(rows), maxlength: String(max) });
  field.value = value;
  return field;
};
const line = (id, max, value = "", placeholder = "") => h("input", { type: "text", class: "input", id, maxlength: String(max),
  value, placeholder, autocomplete: "off" });
const labelled = (field, label, help) => h("div", { class: "field" }, h("label", { for: field.id }, label), field,
  help && h("p", { class: "help" }, help));

// One dialog with its fields; `read()` returns the op fields or a text that says what is missing.
function ask({ title, fields, read, ok = "확인", wide = false, focus }) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => { if (!done) { done = true; resolve(value); } };
    const why = h("p", { class: "help", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn primary" }, ok);
    const dialog = openDialog({
      title, wide, body: [fields, why], footer: [btn("취소", () => dialog.close()), submit],
      onClose: () => finish(null),
      onSubmit: () => busy(submit, async () => {
        let got;
        try {
          got = await read();
        } catch (failure) {
          dialog.setError(failure);
          return;
        }
        if (typeof got === "string") { why.textContent = got; focus?.focus(); return; }
        finish(got);
        dialog.close();
      }),
    });
    (focus || fields.querySelector("input,textarea"))?.focus();
  });
}

// --- query: a pinned answer or a saved question, re-run by the server from its stored SQL --------------------

const shortTime = (iso) => String(iso || "").slice(5, 16).replace("T", " ");
const num = (n) => safeNum(Number(n));

// A number card of a kept table: one row with a number in it, the column name as its label.
function numberOf(data) {
  const choices = numberColumns(data);
  const match = data.column_index === undefined && choices.length === 1 ? choices[0] :
    choices.find((col) => col.index === data.column_index);
  return match ? { value: match.value, label: match.name } : null;
}

// What a result looks like: the number, the chart or the table. `data` holds {columns, rows, truncated}.
function resultView(card, data, { view, chart, number }, key) {
  const figure = number || (view === "number" ? numberOf(data) : null);
  if (view === "number" && figure) {
    const value = figure.value;
    return h("p", { class: "dc-number" },
      h("strong", null, typeof value === "number" ? safeNum(value) : String(value ?? "-")),
      h("span", null, figure.label));
  }
  if (view === "chart" && chart) {
    const box = h("figure", { class: "chart" });
    specs.set(box, { ...chart, title: chart.title === card.title ? "" : chart.title });
    widths.observe(box);
    return h("div", { class: "figure" }, box);
  }
  if (!data.rows?.length) return h("p", { class: "dc-wait" }, "조회 결과가 없습니다.");
  return dataTable(data, { first: 8, key, label: `결과 표: ${card.title}`, card: false });
}

// "<time> 기준 …": the line under a kept result, and the cut when the rows were more than were kept.
const asOf = (text, data) => h("p", { class: "dc-asof" }, text,
  data.truncated ? ` · 앞 ${num(data.rows.length)}행만 저장했습니다` : "");

// A result the person agreed to keep in the card shows while the card is not computed.
function snapshotBody(card, env, why) {
  const snap = card.snapshot;
  const view = card.view === "number" && numberOf(snap) ? "number" : "table";
  const pending = card.state === "pending";
  const running = pending && env.computing(card.id);
  return h("div", { class: "dc-snap" },
    resultView(card, snap, { view }, `dc-${card.id}-snap`),
    h("p", { class: "dc-asof", role: pending ? "status" : null }, `${shortTime(snap.at)} 기준 저장된 결과`,
      snap.truncated ? ` · 앞 ${num(snap.rows.length)}행만 저장했습니다` : "",
      running ? " · 계산 중…" : ""),
    why && h("p", { class: "dc-failed-note", role: "alert" }, icon("warn"), why),
    btn("다시 실행", (e) => busy(e.currentTarget, () => env.retry(card.id)),
      { kind: "small", attrs: { "data-key": `dc-retry-${card.id}`, disabled: running || null } }));
}

function queryBody(card, env) {
  if (card.state !== "ok" && card.snapshot?.columns) {
    return snapshotBody(card, env, card.state === "error" ? card.message || "지금 자료로는 이 조회를 할 수 없습니다." : null);
  }
  if (card.state === "pending") {
    return h("p", { class: "dc-wait", role: "status" },
      env.computing(card.id) ? [h("span", { class: "spin", "aria-hidden": "true" }), "계산 중…"] : "아직 계산하지 않았습니다.");
  }
  if (card.state === "error") {
    return h("div", { class: "dc-failed", role: "alert" },
      h("p", null, icon("warn"), card.message || "지금 자료로는 이 조회를 할 수 없습니다."),
      btn("다시 시도", (e) => busy(e.currentTarget, () => env.retry(card.id)),
        { kind: "small", attrs: { "data-key": `dc-retry-${card.id}` } }));
  }
  if (card.view === "number") {
    const value = card.number.value;
    return h("p", { class: "dc-number" },
      h("strong", null, typeof value === "number" ? safeNum(value) : String(value ?? "-")),
      h("span", null, keywords.decorate(card.number.label ?? "")));  // a label in words: marks like an answer's
  }
  if (card.view === "chart" && card.chart) {
    const box = h("figure", { class: "chart" });
    specs.set(box, { ...card.chart, title: card.chart.title === card.title ? "" : card.chart.title });
    widths.observe(box);
    return h("div", { class: "figure" }, box);
  }
  if (!card.result.rows.length) return h("p", { class: "dc-wait" }, "조회 결과가 없습니다.");
  return dataTable(card.result, { first: 8, key: `dc-${card.id}-table`, label: `결과 표: ${card.title}`, card: false });
}

register("query", { label: "답", glyph: "table", titled: true, body: queryBody });

// --- snap: a result that was put in the card as it was (no SQL, never computed) ---------------------------------

register("snap", {
  label: "저장된 결과", glyph: "table", titled: true,
  body: (card) => h("div", { class: "dc-snap" },
    resultView(card, { columns: card.columns || [], rows: card.rows || [], truncated: card.truncated },
      { view: card.view, chart: card.chart, number: card.number }, `dc-${card.id}-snap`),
    asOf(`${shortTime(card.as_of)} 기준 · 고정한 결과`, { rows: card.rows || [], truncated: card.truncated })),
});

// --- svg: a drawing of an answer, in the strict preview page of the server -----------------------------------------

register("svg", {
  label: "SVG 그림", glyph: "image", titled: true,
  body: (card, env) => h("div", { class: "dc-svg" },
    h("iframe", { sandbox: "", loading: "lazy", referrerpolicy: "no-referrer", title: card.title || "SVG 그림",
      src: `${env.app.base()}/dash/b/${env.page.id}/cards/${card.id}/svg` }),
    card.as_of && h("p", { class: "dc-asof" }, `${shortTime(card.as_of)} 기준 · 고정한 그림`)),
});

// --- pictures: the related pictures of an answer (no SQL, never computed); relpics.js draws them ------------------

register("pictures", {
  label: "관련 그림", glyph: "image", titled: true,
  body: (card, { app }) => relpics.boardBody(app, card),
});

// --- text -----------------------------------------------------------------------------------------------------

register("text", {
  label: "글", glyph: "doc",
  body: (card, env) => (card.text.trim()
    ? markdown(env, card.text, { code: String(card.from?.object || "").startsWith("code:") })
    : h("p", { class: "dc-wait" }, "빈 글입니다.")),
  edit(card) {
    const field = area("dc-text", 10, 20000, card?.text || "");
    return ask({ title: card ? "글 고치기" : "글 카드", wide: true, ok: card ? "바꾸기" : "넣기", focus: field,
      fields: labelled(field, "내용", "마크다운을 쓸 수 있습니다. 20,000자까지."),
      read: () => (field.value.trim() ? { op: "text", text: field.value } : "내용을 적어 주세요.") });
  },
});

// --- link -----------------------------------------------------------------------------------------------------

const wikiHash = (app, address) => `#/${encodeURIComponent(app.state.id)}/${address.slice(2)}`;

register("link", {
  label: "링크", glyph: "link", titled: true,
  body(card, { app }) {
    const inside = card.url.startsWith("#/");
    const anchor = h("a", { class: "dc-link", href: inside ? wikiHash(app, card.url) : card.url,
      rel: inside ? null : "noopener noreferrer",
      onclick: inside ? null : (e) => { e.preventDefault(); app.openExternal(card.url); } },
    icon("link"), h("span", { class: "dc-link-title" }, card.title),
    h("span", { class: "dc-link-url" }, inside ? "앱 안의 문서" : card.url.replace(/^https?:\/\//, "")));
    return anchor;
  },
  edit(card) {
    const title = line("dc-link-title", 80, card?.title || ""), url = line("dc-link-url", 2000, card?.url || "", "https://");
    return ask({ title: card ? "링크 고치기" : "링크 카드", ok: card ? "바꾸기" : "넣기", focus: title,
      fields: [labelled(title, "이름"), labelled(url, "주소", "https://, http://, 또는 #/wiki/… 로 시작합니다.")],
      read: () => (title.value.trim() && /^(https?:\/\/|#\/)\S+$/.test(url.value.trim()) ? { op: "link", title: title.value.trim(), url: url.value.trim() }
        : "이름과 주소(https://, http://, #/ 로 시작)를 적어 주세요.") });
  },
});

// --- image ----------------------------------------------------------------------------------------------------

register("image", {
  label: "그림", glyph: "image",
  body: (card, { app }) => h("img", { class: "dc-image", src: `${app.base()}/dash/assets/${encodeURIComponent(card.asset)}`,
    alt: card.alt || "", loading: "lazy" }),
  edit(card, { app }) {
    const input = h("input", { type: "file", id: "dc-image-file", accept: "image/png,image/jpeg,image/gif,image/webp" });
    const alt = line("dc-image-alt", 300, card?.alt || "");
    return ask({ title: card ? "그림 고치기" : "그림 카드", ok: card ? "바꾸기" : "넣기", focus: input,
      fields: [labelled(input, "그림 파일", card ? "비우면 그림은 그대로 두고 설명만 바꿉니다." : "png, jpg, gif, webp"),
        labelled(alt, "그림 설명", "화면 낭독기가 읽습니다.")],
      async read() {
        const file = input.files[0];
        if (!file && !card) return "그림 파일을 고르세요.";
        let asset = card?.asset;
        if (file) asset = (await app.api(`${app.base()}/dash/assets`, "POST", file)).asset;
        return { op: "image", asset, alt: alt.value.trim() };
      } });
  },
});

// --- wiki page ------------------------------------------------------------------------------------------------

const EMBED = 4000;
const pages = new Map();  // path -> {text} | {error}, for the moment the page is open

async function pageText(app, path) {
  const held = pages.get(path);
  if (held) return held;
  let found;
  try {
    const got = await app.api(`${app.base()}/wiki/pages/${path.split("/").map(encodeURIComponent).join("/")}`);
    found = { text: String(got.text || "").replace(/^---\n[\s\S]*?\n---\n?/, "").trim().slice(0, EMBED) };
  } catch (failure) {
    found = { error: failure.status === 404 ? "문서를 찾을 수 없습니다." : "문서를 읽지 못했습니다." };
  }
  pages.set(path, found);
  return found;
}

export const forgetPages = () => pages.clear();

register("wiki", {
  label: "위키 문서", glyph: "book",
  body(card, env) {
    const { app } = env;
    const box = h("div", { class: "dc-wiki" });
    const open = btn("위키에서 열기", () => { location.hash = `#/${encodeURIComponent(app.state.id)}/wiki/${card.path.split("/").map(encodeURIComponent).join("/")}`; },
      { kind: "quiet small", glyph: "book", attrs: { "data-key": `dc-wiki-${card.id}` } });
    box.append(h("p", { class: "dc-wait", role: "status" }, "문서를 불러오는 중…"));
    pageText(app, card.path).then((got) => {
      if (!box.isConnected && !box.parentNode) return;
      box.replaceChildren(got.error ? h("p", { class: "dc-wait" }, icon("warn"), got.error, " ",
        h("code", { translate: "no" }, card.path)) : markdown(env, got.text), got.error ? null : open);
    });
    return box;
  },
  edit(card) {
    const path = line("dc-wiki-path", 400, card?.path || "", "노트/회의.md");
    return ask({ title: card ? "위키 문서 바꾸기" : "위키 문서 카드", ok: card ? "바꾸기" : "넣기", focus: path,
      fields: labelled(path, "문서 경로", "위키에 있는 문서의 경로입니다. 처음 4,000자만 보여 줍니다."),
      read: () => (path.value.trim() ? { op: "wiki", path: path.value.trim() } : "문서 경로를 적어 주세요.") });
  },
});

// --- diagram: the in-app renderer, with its source one press away ---------------------------------------------

const langOf = (card) => (card?.lang === "mermaid" || card?.lang === "wave" || card?.lang === "mindmap" ? card.lang : "diagram");

register("diagram", {
  label: "다이어그램", glyph: "diagram", titled: true,
  body(card, { app }) {
    const code = codeBlock(card.source, { lang: langOf(card), key: `dc-${card.id}-source` });
    code.hidden = true;
    const toggle = btn("원본 보기", () => {
      code.hidden = !code.hidden;
      toggle.setAttribute("aria-expanded", String(!code.hidden));
      toggle.textContent = code.hidden ? "원본 보기" : "원본 닫기";
    }, { kind: "quiet small", attrs: { "aria-expanded": "false", "data-key": `dc-source-${card.id}` } });
    return h("div", { class: "dc-diagram" }, langOf(card) === "mindmap" ? mindmapNode(app, card.source, {}) : diagramNode(app, card.source, false, langOf(card)),
      h("div", { class: "dc-diagram-foot" }, toggle), code);
  },
  edit(card) {
    const title = line("dc-diagram-title", 80, card?.title || "", "예: 데이터 흐름");
    const source = area("dc-diagram-source", 12, 20000, card?.source || "");
    source.classList.add("mono");
    const kind = h("select", { class: "input", id: "dc-diagram-lang" },
      [["diagram", "상자 다이어그램"], ["mermaid", "mermaid"], ["wave", "파형 (wave)"], ["mindmap", "마인드맵"]].map(([value, label]) => h("option", { value }, label)));
    kind.value = langOf(card);
    return ask({ title: card ? "다이어그램 고치기" : "다이어그램 카드", wide: true, ok: card ? "바꾸기" : "넣기", focus: source,
      fields: [labelled(title, "이름"), labelled(kind, "종류"),
        labelled(source, "원본", "위키의 다이어그램과 같은 글입니다(상자 다이어그램, mermaid 또는 파형).")],
      read: () => (source.value.trim() ? { op: "diagram", title: title.value.trim(), source: source.value, lang: kind.value } : "원본을 적어 주세요.") });
  },
});

// --- app (P4 draws it; until then, a placeholder) -------------------------------------------------------------

register("app", {
  label: "웹 앱", glyph: "window", titled: true,
  body: () => h("div", { class: "dc-wait-app" },
    h("p", { class: "dc-wait" }, icon("window"), "웹 앱 카드 · 원본은 저장되어 있고 아직 실행하지 않습니다"),
    h("p", { class: "dc-wait" }, SOON)),
});

// --- slot: a place held for an answer -------------------------------------------------------------------------

const WANT = { number: "숫자", chart: "차트", table: "표", app: "웹 앱" };
const SLOT_ICON = { number: "gauge", chart: "trend", table: "table", app: "window" };

register("slot", {
  label: "빈 칸", glyph: "plus",
  body: (card, env) => {
    const name = WANT[card.want] || "카드";
    const fillable = card.want !== "app";
    return h(fillable ? "button" : "div", { class: "dc-slot", title: card.hint || null,
      ...(fillable ? { type: "button", "data-key": `dc-fill-${card.id}`, onclick: () => env.fill(card) } : {}) },
    h("span", { class: "dc-slot-label" }, icon(SLOT_ICON[card.want] || "plus"), fillable ? `${name} 채우기` : `${name} 자리`),
    card.hint && h("span", { class: "help" }, card.hint));
  },
});
