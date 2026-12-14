// Diagrams in a note (design wiki more §6): the server draws the SVG, it is shown as a picture, which
// runs no script and loads nothing. The code block stays until the drawing comes, and after a refusal.
import { h, btn, codeBlock } from "./ui.js";

const drawn = new Map();   // theme + source -> the reply, or {error}
const KEEP = 60;
let base = null, api = null;

const theme = () => (document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light");

async function ask(source) {
  const key = `${theme()}\n${source}`;
  let found = drawn.get(key);
  if (found) return found;
  try {
    found = await api(`${base}/wiki/diagram`, "POST", { source, theme: theme() });
  } catch (error) {
    if (error.code !== "diagram") return { error: error.message || String(error) };  // not kept: tried again
    found = { error: error.message };
  }
  drawn.set(key, found);
  if (drawn.size > KEEP) drawn.delete(drawn.keys().next().value);
  return found;
}

const dataUrl = (svg) => {
  let binary = "";
  for (const byte of new TextEncoder().encode(svg)) binary += String.fromCharCode(byte);
  return `data:image/svg+xml;base64,${btoa(binary)}`;
};

function show(figure, source, reply) {
  if (reply.error) {
    figure.replaceChildren(codeBlock(source, { lang: "mermaid" }),
      h("p", { class: "help wk-diagram-why", role: "note" }, reply.error));
    return;
  }
  const name = source.split("\n").map((line) => line.trim()).filter((line) => line && !line.startsWith("%%"))[1] || "";
  const picture = h("img", { src: dataUrl(reply.svg), width: String(reply.width), height: String(reply.height),
    alt: `다이어그램: ${name.slice(0, 80)}` });
  const code = codeBlock(source, { lang: "mermaid" });
  code.hidden = true;
  const toggle = btn("코드 보기", () => {
    code.hidden = !code.hidden;
    toggle.setAttribute("aria-expanded", String(!code.hidden));
  }, { kind: "quiet small", attrs: { "aria-expanded": "false" } });
  figure.replaceChildren(h("div", { class: "wk-diagram-view" }, picture), toggle, code);
}

function paint(figure, source, wait) {
  const held = drawn.get(`${theme()}\n${source}`);
  if (held) { show(figure, source, held); return; }
  setTimeout(async () => {
    if (wait && !figure.isConnected) return;   // the preview has moved on: nothing is asked for it
    const reply = await ask(source);
    show(figure, source, reply);
  }, wait);
}

// The `diagram` hook of markdown.js. `live`: the preview of the text being typed.
export function diagramNode(app, source, live = false) {
  base = app.base();
  api = app.api;
  const figure = h("figure", { class: "wk-diagram" }, codeBlock(source, { lang: "mermaid" }));
  figure.source = source;
  paint(figure, source, live ? 300 : 0);
  return figure;
}

new MutationObserver(() => {
  for (const figure of document.querySelectorAll("figure.wk-diagram")) if (figure.source) paint(figure, figure.source, 0);
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
