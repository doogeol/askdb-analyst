// The deck viewer (design §8.4). It draws the same deck model the .pptx file is made from, on a
// 16:9 "paper" sized in cqw, with the geometry of slides.py (1 inch = 7.5cqw). A diagram is the server's SVG of
// the one layout engine (diagram_svg.py) the file's shapes are made of; a picture is the conversation's own.
import { h, btn, callout, codeBlock, cellText, toast, fill, openDialog, switchControl, downloadFrom } from "./ui.js";
import { parse, render } from "./markdown.js";

const NUMERIC = /^[+-]?[0-9][0-9,]*(\.[0-9]+)?%?$/;
const WIDE = /[ᄀ-ᅟ⺀-꓏가-힣豈-﫿︰-﹏＀-｠￠-￦]/;

// `source` is the deck JSON, `file` the .pptx. `code`: the ```slides text, shown if the deck fails.
export function deckViewer({ app, source, file, code, name }) {
  const root = h("div", { class: "deck" });

  const load = async () => {
    fill(root, h("div", { class: "deck-skel", "aria-busy": "true" }, h("span", { class: "sr" }, "슬라이드를 불러오는 중")));
    try {
      const deck = await app.api(source);
      if (!deck.slides?.length) throw new Error("보여 줄 슬라이드가 없습니다.");
      fill(root, ...viewer(app, deck, file, name, source));
    } catch (error) {
      fill(root,
        callout("crit", h("p", { class: "message" }, error.message), {
          head: "슬라이드를 만들지 못했습니다",
          action: btn("다시 시도", load, { kind: "small" }),
        }),
        code !== undefined && code !== null && codeBlock(code, { lang: "" }));
    }
  };

  fill(root, h("div", { class: "deck-skel", "aria-busy": "true" }, h("span", { class: "sr" }, "슬라이드를 불러오는 중")));
  const seen = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    seen.disconnect();
    load();
  }, { rootMargin: "200px" });
  seen.observe(root);
  return root;
}

function viewer(app, deck, file, name, source) {
  // Where the pictures of the conversation are: beside its entries; a related picture's thumbnail under its answer.
  const pictures = { chat: String(source).split("/entries/")[0], entry: String(source).split("/deck")[0] };
  const total = deck.slides.length;
  let at = 0;
  const stage = h("div", { class: "deck-stage paper lk-light" });
  const count = h("span", { class: "deck-count", "aria-live": "polite" });
  const arrow = (glyph, label, step) => btn(null, () => show(at + step),
    { kind: "quiet iconbtn small", glyph, attrs: { "aria-label": label, "data-tip": label } });
  const prev = arrow("left", "이전 장", -1);
  const next = arrow("right", "다음 장", 1);

  const full = h("div", {
    class: "deck-full", tabindex: "0", role: "group", "aria-roledescription": "슬라이드",
    "aria-label": `${name || "슬라이드"}: ${deck.title || ""}`,
    onkeydown: (event) => {
      const step = { ArrowLeft: -1, PageUp: -1, ArrowRight: 1, PageDown: 1 }[event.key]
        ?? (event.key === " " && document.fullscreenElement === full ? 1 : null);
      const jump = event.key === "Home" ? 0 : event.key === "End" ? total - 1 : null;
      if (step === null && jump === null) return;
      if (event.target !== full && event.target !== stage) return;  // a link inside the slide
      event.preventDefault();
      show(jump ?? at + step);
    },
    onclick: (event) => {
      if (document.fullscreenElement === full && !event.target.closest("a")) show(at + 1);
    },
  }, stage);

  function show(index) {
    at = Math.max(0, Math.min(total - 1, index));
    const tip = document.getElementById("tip");
    if (tip) tip.style.display = "none";
    tip?.classList.remove("ch-tip");  // a chart's readout (chart.js) goes with its slide
    stage.replaceChildren(slideNode(app, deck.slides[at], at + 1, total, pictures));
    count.textContent = `${at + 1} / ${total}`;
    prev.disabled = at === 0;
    next.disabled = at === total - 1;
  }

  const fullButton = btn("전체 화면", async () => {
    try {
      await full.requestFullscreen();
      full.focus();
    } catch {
      toast("전체 화면을 열 수 없습니다.");
    }
  }, { kind: "quiet small", glyph: "full" });

  show(0);
  return [full, h("div", { class: "deck-bar" },
    h("div", { class: "deck-nav" }, prev, count, next),
    fullButton,
    btn("내려받기", () => exportDeck(app, file),
      { kind: "quiet small", glyph: "down", attrs: { "aria-label": "슬라이드를 PPTX 파일로 내려받기", "aria-haspopup": "dialog" } }))];
}

// --- 파워포인트로 내려받기 -------------------------------------------------------------------------
// The export options (slides.OPTION_DEFAULTS, read by the deck.pptx route from the query string). The choices
// are remembered in the app's preferences ("slidesOptions", checked on read), the same for every project.

let exportSeq = 0;

// `file` is the deck.pptx address (already carrying block= and, with 고급 기능 표시 off, sql=0).
export function exportDeck(app, file, fallback = "askdb.pptx") {
  const saved = app.pref("slidesOptions");
  const seq = ++exportSeq;
  const radios = (name, legend, choices, current, help) => {
    const helpId = help ? `${name}-help-${seq}` : null;
    return h("fieldset", { class: "deck-opt", "aria-describedby": helpId },
      h("legend", null, legend),
      h("div", { class: "deck-opt-row" }, choices.map(([value, label]) => h("label", { class: "check" },
        h("input", { type: "radio", name: `${name}-${seq}`, value, checked: value === current }), label))),
      help && h("p", { class: "help", id: helpId }, help));
  };
  const template = radios("deck-template", "템플릿", [["light", "밝은 테마"], ["dark", "어두운 테마"]], saved.template);
  const density = radios("deck-density", "슬라이드 수", [["brief", "간단"], ["normal", "보통"], ["detailed", "자세히"]],
    saved.density, "자동 구성은 한 장에 핵심을 최대 세 가지로 추립니다. 간단은 두 가지와 그림 위주로, 자세히는 본문과 부록까지 펼칩니다. 긴 설명은 발표자 노트에서 확인하세요.");
  const rowsId = `deck-rows-${seq}`;
  const rows = h("input", { type: "number", class: "input deck-rows", id: rowsId, min: "6", max: "20", step: "1",
    inputmode: "numeric", value: String(saved.rows), "aria-describedby": `${rowsId}-help` });
  const switches = [["code", "코드 포함"], ["notes", "발표자 노트 포함"], ["cover", "제목 슬라이드 포함"],
    ["marks", "키워드 색 포함"]].map(([key, label]) => [key, switchControl({ label, checked: saved[key] })]);
  const ok = h("button", { type: "submit", class: "btn primary" }, "내려받기");
  const picked = (box) => box.querySelector("input:checked")?.value;
  const dialog = openDialog({
    title: "파워포인트로 내려받기",
    cls: "deck-export",
    body: [template, density,
      h("div", { class: "field" }, h("label", { for: rowsId }, "표 최대 행"), rows,
        h("p", { class: "help", id: `${rowsId}-help` }, "한 장의 표에 넣을 최대 행 수입니다 (6–20).")),
      h("div", { class: "deck-switches" }, switches.map(([, control]) => control))],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      const typed = Number(rows.value);
      const chosen = {
        template: picked(template), density: picked(density),
        rows: Number.isFinite(typed) && rows.value.trim() ? Math.min(20, Math.max(6, Math.round(typed))) : saved.rows,
        ...Object.fromEntries(switches.map(([key, control]) => [key, control.checked])),
      };
      app.setPref("slidesOptions", chosen);
      const options = app.pref("slidesOptions");  // what was kept, checked as it is read
      dialog.close();
      downloadFrom(withOptions(file, options), fallback);
    },
  });
  template.querySelector("input:checked")?.focus({ preventScroll: true });
}

// The address with the options as the query string the route reads ("0"/"1" for the switches).
export function withOptions(file, options) {
  const query = Object.entries(options)
    .map(([key, value]) => `${key}=${encodeURIComponent(typeof value === "boolean" ? (value ? "1" : "0") : String(value))}`)
    .join("&");
  return `${file}${String(file).includes("?") ? "&" : "?"}${query}`;
}

// --- one slide ----------------------------------------------------------------------------------

// Inline Markdown only, as md.inline reads it for the file. The leading "." keeps a line that
// begins like a list or a heading from being read as one; it is removed again.
function inline(app, value) {
  const ctx = { openExternal: app.openExternal };
  return String(value ?? "").split("\n").flatMap((line, i) => {
    const [block] = parse(`.${line}`);
    const nodes = block?.inline ? [...block.inline] : [{ type: "text", text: `.${line}` }];
    if (nodes[0]?.type === "text") nodes[0] = { type: "text", text: nodes[0].text.slice(1) };
    const [node] = render([{ type: "paragraph", inline: nodes }], ctx);
    return [i ? h("br") : null, ...node.childNodes];
  });
}

function slideNode(app, slide, number, total, pictures) {
  if (slide.kind === "title" || slide.kind === "section") {
    return h("div", { class: `slide ${slide.kind === "title" ? "slide-cover" : "slide-section"}` },
      h("div", { class: "slide-rule" }),
      h("p", { class: "slide-title" }, inline(app, slide.title)),
      slide.subtitle && h("p", { class: "slide-subtitle" }, inline(app, slide.subtitle)));
  }
  const blocks = slide.blocks || [];
  const foot = h("p", { class: "slide-foot" }, h("span", null, `askdb · ${app.projectName?.() || app.state.id}`), h("span", null, `${number} / ${total}`));
  if (slide.kind === "quote") {
    const quote = blocks.find((b) => b.type === "quote");
    return h("div", { class: "slide slide-quote" },
      h("blockquote", { class: "slide-quote-text" }, inline(app, quote?.text ?? "")),
      h("p", { class: "slide-quote-source" }, String(slide.title ?? "")),
      foot);
  }
  const bullets = blocks.reduce((n, b) => n + (b.type === "bullets" ? b.items.length : 0), 0);
  const halves = blocks.length === 2 && blocks.every((b) => b.type === "chart" || b.type === "table");
  const kind = { summary: " roomy", appendix: " small" }[slide.kind] || "";
  let body;
  if (slide.kind === "two_column") {
    // the bullets split in two, as slide_plan._two_columns does
    const items = blocks.filter((b) => b.type === "bullets").flatMap((b) => b.items);
    const half = Math.ceil(items.length / 2);
    body = h("div", { class: "slide-cols" }, [items.slice(0, half), items.slice(half)].map((chunk) =>
      blockNode(app, { type: "bullets", items: chunk }, pictures)));
  } else {
    body = blocks.map((block) => blockNode(app, block, pictures));
  }
  const statement = slide.focus && blocks.length === 1 && blocks[0].type === "para" && blocks[0].text.length <= 84;
  const smallTable = blocks.length === 1 && blocks[0].type === "table" && blocks[0].rows.length <= 5 &&
    blocks[0].columns.length <= 5 && [blocks[0].columns, ...blocks[0].rows].every((r) => r.every((v) => String(v).length <= 12));
  const cls = statement ? " statement" : slide.focus ? " focused" : smallTable ? " exhibit" : "";
  const pair = statement && slide.comparison;
  const title = pair ? [pair[0], " → ", h("strong", null, pair[1])] : inline(app, slide.headline || slide.title);
  if (statement && slide.action) {
    body = h("dl", { class: "slide-action" }, Object.entries(slide.action).map(([label, value]) =>
      h("div", null, h("dt", null, label), h("dd", null, value))));
  }
  return h("div", { class: "slide" + cls },
    statement && slide.topic && slide.topic.length <= 32 && h("p", { class: "slide-topic" }, slide.topic),
    h("p", { class: pair ? "slide-title change" : "slide-title" }, h("span", null, title)),
    h("div", { class: "slide-rule" }),
    h("div", { class: `slide-body${halves ? " halves" : ""}${bullets > 6 ? " dense" : ""}${kind}` },
      slide.lead && h("p", { class: "slide-lead" }, inline(app, slide.lead)),
      body),
    foot);
}

function blockNode(app, block, pictures) {
  switch (block.type) {
    case "bullets":
      return h("ul", { class: "slide-bullets" }, block.items.map((item) =>
        h("li", { class: `lv${item.level || 0}` }, inline(app, item.text))));
    case "para": return h("p", { class: "slide-para" }, inline(app, block.text));
    case "note": return h("p", { class: "slide-note" }, inline(app, block.text));
    case "quote": return h("blockquote", { class: "slide-quote-text" }, inline(app, block.text));
    case "code": return h("div", { class: "slide-codebox" },
      h("pre", { class: "slide-code", translate: "no" }, block.text),
      block.more > 0 && h("p", { class: "slide-note" }, `… 이하 ${block.more}줄은 부록과 노트에`));
    case "table": return tableNode(block);
    case "chart": return chartNode(block);
    case "diagram": return diagramNode(block);
    case "image": return block.svg ? svgImageNode(block) : imageNode(app, block, pictures);
    case "kpi": return kpiNode(block);
    case "callout": return calloutNode(app, block);
    case "app": return appNode(block);
    default: return null;
  }
}

// --- KPI tiles: numbers as slide_plan.kpi_value writes them (Korean 만/억/조) -----------------------------

const KPI_UNITS = [[1e12, "조"], [1e8, "억"], [1e4, "만"]];
const KPI_SCALED = ["원", "명", "건", "개", ""];
const KPI_STICK = ["원", "%", "건", "명", "개", "회", "배", "점"];

const commas = (text) => text.replace(/^(-?)(\d+)/, (_, sign, digits) => sign + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
const trimZeros = (text) => text.replace(/0+$/, "").replace(/\.+$/, "");

// Python's f"{x:.{f}f}": an exact tie rounds half to even (toFixed rounds it up).
function fixed(x, f) {
  const out = x.toFixed(f);
  if (Math.abs(x) >= 1e21) return out;
  const [whole, frac = ""] = Math.abs(x).toFixed(100).split(".");
  if (!/^50*$/.test(frac.slice(f))) return out;
  const kept = frac.slice(0, f);
  if (Number((kept || whole).at(-1)) % 2) return out;
  return `${x < 0 ? "-" : ""}${whole}${f ? `.${kept}` : ""}`;
}

const pyText = (value) => value === null || value === undefined ? "None" : value === true ? "True" : value === false ? "False"
  : typeof value === "number" ? (Number.isNaN(value) ? "nan" : value > 0 ? "inf" : "-inf") : String(value);

// A port of slide_plan.kpi_value: 12.3억, 1,234만, 98.5 — then the unit (원, %, 건 stick to the number).
export function kpiValue(value, unit = "") {
  unit = unit ?? "";
  let text;
  if (typeof value === "number" && Number.isFinite(value)) {
    for (const [size, word] of KPI_UNITS) {
      if (Math.abs(value) >= size && KPI_SCALED.includes(unit)) {
        const shown = trimZeros(commas(fixed(value / size, 1)));
        return unit ? `${shown}${word}${unit}` : `${shown}${word}`;
      }
    }
    text = Number.isInteger(value) ? commas(BigInt(value).toString()) : trimZeros(commas(fixed(value, 2)));
  } else {
    text = pyText(value);
  }
  if (!unit) return text;
  return KPI_STICK.includes(unit) || [...unit].length <= 1 ? `${text}${unit}` : `${text} ${unit}`;
}

function kpiNode(block) {
  const items = (block.items || []).slice(0, 8);
  const grid = h("div", { class: `slide-kpi${items.length > 4 ? " two-rows" : ""}` }, items.map((item) => {
    const delta = String(item.delta ?? "");
    const up = !/^\s*[-−▼]/.test(delta);
    const mark = up && !delta.startsWith("▲") ? "▲ " : !up && !delta.startsWith("▼") ? "▼ " : "";
    return h("div", { class: "kpi-tile" },
      h("p", { class: "kpi-label" }, String(item.label ?? "")),
      h("p", { class: "kpi-value" }, kpiValue(item.value, item.unit ?? "")),
      delta && h("p", { class: `kpi-delta ${up ? "good" : "bad"}` }, mark + delta.replace(/^[▲▼ ]+/, "")));
  }));
  grid.style.setProperty("--per-row", String(items.length <= 4 ? Math.max(items.length, 1) : Math.ceil(items.length / 2)));
  return h("div", { class: "slide-kpi-wrap" }, grid, block.note && h("p", { class: "slide-note" }, String(block.note)));
}

function calloutNode(app, block) {
  const kind = ["warn", "tip"].includes(block.kind) ? block.kind : "note";
  const word = { warn: "주의", tip: "팁", note: "참고" }[kind];
  return h("div", { class: `slide-callout ${kind}` },
    h("p", { class: "slide-callout-title" }, inline(app, block.title || word)),
    block.text && h("p", { class: "slide-callout-text" }, inline(app, block.text)));
}

// A web app the answer made: a card with its title and words, never its HTML.
function appNode(block) {
  return h("div", { class: "slide-app" },
    h("p", { class: "slide-app-kind" }, "AI가 만든 앱"),
    h("p", { class: "slide-app-title" }, String(block.title || "앱")),
    block.text && h("p", { class: "slide-app-text" }, String(block.text)),
    h("p", { class: "slide-note" }, "움직이는 앱은 askdb에서 답변을 열어 실행하세요."));
}

// SVG text as a data: address for an <img>, which runs no script and loads nothing; null if it cannot be made.
function svgSource(svg) {
  try {
    let binary = "";
    for (const byte of new TextEncoder().encode(String(svg || ""))) binary += String.fromCharCode(byte);
    return `data:image/svg+xml;base64,${btoa(binary)}`;
  } catch {
    return null;
  }
}

function svgImageNode(block) {
  const src = svgSource(block.svg);
  const alt = String(block.alt || "SVG 그림");
  if (!src) return h("p", { class: "slide-missing" }, `그림을 보여 줄 수 없습니다: ${alt}`);
  return h("figure", { class: "slide-diagram" }, h("img", { src, alt }));
}

const width = (text) => [...text].reduce((n, c) => n + (WIDE.test(c) ? 2 : 1), 0);

// A drawn diagram: the server's SVG (askdb/diagram_svg.py) as a picture, which runs nothing and loads nothing;
// the .pptx draws the same scene as shapes.
function diagramNode(block) {
  const name = String(block.text || "").split("\n").map((line) => line.trim()).find((line) => line && !line.startsWith("%%")) || "";
  const src = svgSource(block.svg);
  const alt = block.alt ? String(block.alt) : `다이어그램: ${name.slice(0, 80)}`;
  return h("figure", { class: "slide-diagram" },
    src ? h("img", { src, width: String(block.width), height: String(block.height), alt })
      : h("p", { class: "slide-missing" }, `다이어그램을 보여 줄 수 없습니다: ${alt}`),
    block.caption && h("figcaption", null, String(block.caption)));
}

// Inches of each column, as slides.py `_column_widths` gives them.
const BODY_W = 12.13;
function columnWidths(columns, rows) {
  const unit = (12 * 0.55) / 72;
  const natural = [], least = [];
  columns.forEach((name, i) => {
    const texts = [String(name).slice(0, 80), ...rows.slice(0, 36).filter((row) => i < row.length).map((row) => cellText(row[i]).slice(0, 80))];
    const longest = Math.max(...texts.map(width));
    const word = Math.max(...texts.flatMap((t) => (t.split(/\s+/).filter(Boolean).length ? t.split(/\s+/).filter(Boolean) : [""])).map(width));
    natural.push(Math.min(Math.max(longest, 4), 40) * unit + 0.2);
    least.push(Math.min(Math.max(word, 4), 14, Math.max(longest, 4)) * unit + 0.2);
  });
  const sum = (list) => list.reduce((a, b) => a + b, 0);
  if (sum(natural) <= BODY_W) return natural.map((w) => (BODY_W * w) / sum(natural));
  if (sum(least) >= BODY_W) return least.map((w) => (BODY_W * w) / sum(least));
  const want = natural.map((n, i) => n - least[i]);
  const spare = BODY_W - sum(least);
  return least.map((l, i) => l + (spare * want[i]) / (sum(want) || 1));
}

function tableNode(block) {
  const { columns, rows, note, summary } = block;
  const filled = (v) => v !== null && v !== undefined && v !== "";
  const right = columns.map((_, i) => {
    const values = rows.map((row) => row[i]).filter(filled);
    return values.length > 0 && values.every((v) => typeof v === "number" || (typeof v === "string" && NUMERIC.test(v.trim())));
  });
  const widths = columnWidths(columns, rows);
  const cell = (tag, value, i) => h(tag, { class: right[i] ? "n" : null }, cellText(value));
  return h("div", { class: "slide-table" },
    h("table", null,
      h("colgroup", null, widths.map((w) => {
        const col = h("col");
        col.style.width = `${(100 * w) / BODY_W}%`;
        return col;
      })),
      h("thead", null, h("tr", null, columns.map((c, i) => cell("th", c, i)))),
      h("tbody", null, rows.map((row) => h("tr", null, columns.map((_, i) => cell("td", row[i], i)))))),
    summary && h("p", { class: "slide-note slide-summary" }, String(summary)),
    note && h("p", { class: "slide-note" }, String(note)));
}

// --- a picture: the conversation's own, or one 그림 읽기 kept -----------------------------------------------

function imageNode(app, block, pictures) {
  const ref = block.ref || {};
  const src = ref.chat ? `${pictures.chat}/images/${encodeURIComponent(ref.chat)}`
    : ref.read ? `${app.base()}/images/${encodeURIComponent(ref.read)}/file?source=${encodeURIComponent(ref.source || "")}` : null;
  // a related picture (관련 그림) whose original is not kept: the thumbnail kept with the answer
  const thumb = ref.related === true && typeof ref.rid === "string"
    ? `${pictures.entry}/related/${encodeURIComponent(ref.rid)}/thumb` : null;
  const ratio = block.width && block.height ? block.height / block.width : 0.75;
  const tall = Math.max(Math.min(5.1 - 0.35, 12.13 * ratio), 1.2);
  const figure = h("figure", { class: "slide-image" });
  figure.style.height = `${(tall + 0.35) * 7.5}cqw`;
  const missing = () => figure.replaceChildren(h("p", { class: "slide-missing" }, `사진을 읽지 못해 넣지 못했습니다: ${block.alt || ""}`));
  if (!src) { missing(); return figure; }
  const img = h("img", { src, alt: block.alt || "", loading: "lazy", decoding: "async" });
  img.addEventListener("error", function failed() {
    if (thumb && img.getAttribute("src") !== thumb) { img.src = thumb; return; }
    img.removeEventListener("error", failed);
    missing();
  });
  figure.append(img, h("figcaption", null, block.alt || ""));
  return figure;
}

// Drawn on a detached figure, where chart.js takes its 880 px default: the viewBox then scales
// with the slide, text included.
function chartNode(block) {
  const spec = block.spec;
  const figure = h("figure", { class: "chart" });
  try {
    window.drawChart(figure, document.getElementById("tip"), spec, { table: false });  // a slide shows its own table
  } catch (error) {
    console.error(error);
  }
  if (!figure.querySelector("svg")) {
    return h("p", { class: "slide-note" }, "차트를 그릴 수 없습니다. PPTX 파일에서 확인하세요.");
  }
  return h("div", { class: "slide-chart" }, figure, block.note && h("p", { class: "slide-note" }, String(block.note)));
}
