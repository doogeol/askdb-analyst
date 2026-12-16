// The deck viewer (design §8.4). It draws the same deck model the .pptx file is made from, on a
// white 16:9 "paper" sized in cqw, with the geometry of slides.py (1 inch = 7.5cqw).
import { h, icon, btn, callout, codeBlock, cellText, toast, fill } from "./ui.js";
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
      fill(root, ...viewer(app, deck, file, name));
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

function viewer(app, deck, file, name) {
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
    stage.replaceChildren(slideNode(app, deck.slides[at], at + 1));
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
    h("a", { class: "btn quiet small", href: file, download: "", "aria-label": "슬라이드를 PPTX 파일로 내려받기" },
      icon("down"), "내려받기"))];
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

function slideNode(app, slide, number) {
  if (slide.kind === "title") {
    return h("div", { class: "slide slide-cover" },
      h("div", { class: "slide-rule" }),
      h("p", { class: "slide-title" }, inline(app, slide.title)),
      slide.subtitle && h("p", { class: "slide-subtitle" }, inline(app, slide.subtitle)));
  }
  const blocks = slide.blocks || [];
  const bullets = blocks.reduce((n, b) => n + (b.type === "bullets" ? b.items.length : 0), 0);
  const halves = blocks.length === 2 && blocks.every((b) => b.type === "chart" || b.type === "table");
  return h("div", { class: "slide" },
    h("p", { class: "slide-title" }, inline(app, slide.title)),
    h("div", { class: "slide-rule" }),
    h("div", { class: `slide-body${halves ? " halves" : ""}${bullets > 6 ? " dense" : ""}` },
      blocks.map((block) => blockNode(app, block))),
    h("p", { class: "slide-foot" }, h("span", null, `askdb · ${app.state.id}`), h("span", null, String(number))));
}

function blockNode(app, block) {
  switch (block.type) {
    case "bullets":
      return h("ul", { class: "slide-bullets" }, block.items.map((item) =>
        h("li", { class: `lv${item.level || 0}` }, inline(app, item.text))));
    case "para": return h("p", { class: "slide-para" }, inline(app, block.text));
    case "note": return h("p", { class: "slide-note" }, inline(app, block.text));
    case "code": return h("pre", { class: "slide-code", translate: "no" }, block.text);
    case "table": return tableNode(block);
    case "chart": return chartNode(block.spec);
    case "diagram": return diagramNode(block);
    default: return null;
  }
}

const width = (text) => [...text].reduce((n, c) => n + (WIDE.test(c) ? 2 : 1), 0);

// A drawn diagram: the server's SVG (askdb/diagram_svg.py) as a picture, which runs nothing and loads nothing;
// the .pptx draws the same scene as shapes.
function diagramNode(block) {
  let binary = "";
  for (const byte of new TextEncoder().encode(block.svg || "")) binary += String.fromCharCode(byte);
  const name = String(block.text || "").split("\n").map((line) => line.trim()).find((line) => line && !line.startsWith("%%")) || "";
  return h("figure", { class: "slide-diagram" },
    h("img", { src: `data:image/svg+xml;base64,${btoa(binary)}`, width: String(block.width), height: String(block.height),
      alt: `다이어그램: ${name.slice(0, 80)}` }));
}

function tableNode(block) {
  const { columns, rows, note } = block;
  const filled = (v) => v !== null && v !== undefined && v !== "";
  const right = columns.map((_, i) => {
    const values = rows.map((row) => row[i]).filter(filled);
    return values.length > 0 && values.every((v) => typeof v === "number" || (typeof v === "string" && NUMERIC.test(v.trim())));
  });
  // The column shares of slides.py `_column_widths`.
  const weights = columns.map((title, i) => {
    const longest = Math.max(width(String(title).slice(0, 80)),
      ...rows.map((row) => width(cellText(row[i]).slice(0, 80))));
    return Math.min(Math.max(longest, 6), 40) + 2;
  });
  const total = weights.reduce((a, b) => a + b, 0) || 1;
  const cell = (tag, value, i) => h(tag, { class: right[i] ? "n" : null }, cellText(value));
  return h("div", { class: "slide-table" },
    h("table", null,
      h("colgroup", null, weights.map((w) => {
        const col = h("col");
        col.style.width = `${(100 * w) / total}%`;
        return col;
      })),
      h("thead", null, h("tr", null, columns.map((c, i) => cell("th", c, i)))),
      h("tbody", null, rows.map((row) => h("tr", null, columns.map((_, i) => cell("td", row[i], i)))))),
    note && h("p", { class: "slide-note" }, note));
}

// Drawn on a detached figure, where chart.js takes its 880 px default: the viewBox then scales
// with the slide, text included.
function chartNode(spec) {
  const figure = h("figure", { class: "chart" });
  try {
    window.drawChart(figure, document.getElementById("tip"), spec, { table: false });  // a slide shows its own table
  } catch (error) {
    console.error(error);
  }
  if (!figure.querySelector("svg")) {
    return h("p", { class: "slide-note" }, "차트를 그릴 수 없습니다. PPTX 파일에서 확인하세요.");
  }
  return h("div", { class: "slide-chart" }, figure);
}
