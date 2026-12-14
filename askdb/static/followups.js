// "이어서 물어보기" (design-ask-dashboard §A4): up to three questions under the last answer. The text
// is the model's, so it is drawn as text and sent only when a person presses it.
import { h, fill } from "./ui.js";

const drawn = new WeakMap();  // box -> what it shows

// entry: the last answer of the conversation, or null while there is none to follow. held: why a
// question cannot be sent now ("" when it can). ask(text) sends it.
export function paint(box, { entry, held, ask }) {
  const texts = entry && !entry.error && !entry.clarification && Array.isArray(entry.followups)
    ? entry.followups.filter((t) => typeof t === "string" && t).slice(0, 3) : [];
  const key = texts.length ? JSON.stringify([entry.id, texts, held]) : "";
  if (drawn.get(box) === key) return;
  drawn.set(box, key);
  fill(box, texts.length > 0 && h("section", { class: "followups", "aria-label": "이어서 물어보기" },
    h("p", { class: "followups-label", "aria-hidden": "true" }, "이어서 물어보기"),
    h("div", { class: "followups-list" }, texts.map((text, i) => h("button", { type: "button", class: "followup",
      "data-key": `followup-${entry.id}-${i}`, "aria-disabled": held ? "true" : null, "data-tip": held || null,
      onclick: (e) => { if (e.currentTarget.getAttribute("aria-disabled") !== "true") ask(text); } }, text)))));
}
