// 본문 너비 (설정 › 화면, the 너비 button of the 대화 and 위키 heads, Ctrl+Shift+.): how wide the chat and wiki text runs.
// The choice is a UI pref (app.pref / app.setPref, like 밀도); the root attributes are what layout.css reads. layout.js sets
// them before the first paint, this module keeps them in step afterwards (also when another window changes them).
import { h, icon, toast } from "./ui.js";

export const WIDTHS = ["fit", "wide", "normal", "narrow"];  // the order the button walks through
export const WIDTH_WORDS = { fit: "화면에 맞춤", wide: "넓게", normal: "보통", narrow: "좁게" };
export const SHORTCUT = "Ctrl+Shift+.";

let app = null;
let measureSwitch = null;
const root = document.documentElement;

export const widthOf = (value) => (WIDTHS.includes(value) ? value : "fit");
export const nextWidth = (value) => WIDTHS[(WIDTHS.indexOf(widthOf(value)) + 1) % WIDTHS.length];
const current = () => widthOf(app?.pref("width"));
const measureOn = () => app?.pref("measure") === true;
const infoShown = () => app?.pref("wkInfo") !== false;

// The words of the head button: what it is now and what a press makes it.
export const widthLabel = (value) => `본문 너비: ${WIDTH_WORDS[widthOf(value)]}. 누르면 ${WIDTH_WORDS[nextWidth(value)]} (${SHORTCUT})`;

export function apply() {
  const value = current();
  root.setAttribute("data-width", value);
  root.setAttribute("data-measure", measureOn() ? "on" : "off");
  if (infoShown()) root.removeAttribute("data-wkinfo");
  else root.setAttribute("data-wkinfo", "off");
  for (const button of document.querySelectorAll("[data-key=width-cycle]")) {
    button.setAttribute("aria-label", widthLabel(value));
    button.setAttribute("data-tip", widthLabel(value));
  }
  for (const button of document.querySelectorAll("[data-key=wk-info-toggle]")) {
    button.setAttribute("aria-pressed", String(infoShown()));
  }
  for (const radio of document.querySelectorAll("input[name=width]")) radio.checked = radio.value === value;
  if (measureSwitch && measureSwitch.checked !== measureOn()) measureSwitch.setChecked(measureOn());
}

export function choose(value, say = false) {
  const next = widthOf(value);
  app.setPref("width", next);
  apply();
  if (say) toast(`본문 너비: ${WIDTH_WORDS[next]}`);
}

export const cycle = (say = true) => choose(nextWidth(current()), say);

// The 너비 button of a view head (대화, 위키).
export function button() {
  const value = current();
  return h("button", { type: "button", class: "btn quiet iconbtn vh-width", "data-key": "width-cycle",
    "aria-label": widthLabel(value), "data-tip": widthLabel(value), onclick: () => cycle(true) }, icon("width"));
}

// 위키: the outline, backlinks and properties pane beside the page, put away or back while it is docked.
export function infoButton() {
  return h("button", { type: "button", class: "btn quiet iconbtn vh-wkinfo", "data-key": "wk-info-toggle",
    "aria-label": "개요 패널", "data-tip": "개요 패널 보이기·숨기기", "aria-pressed": String(infoShown()),
    onclick: () => { app.setPref("wkInfo", !infoShown()); apply(); } }, icon("panel"));
}

// 설정 › 화면: the four widths and the 글줄 길이 제한 switch, built with the screen's own row makers.
export function settingRows(segment, switchControl) {
  measureSwitch = switchControl({ label: "글줄 길이 제한", checked: measureOn(), key: "measure", describedby: "measure-help",
    onchange: (next) => { app.setPref("measure", !!next); apply(); } });
  return [
    segment("width", "본문 너비", WIDTHS.map((value) => [value, WIDTH_WORDS[value]]), current(), (value) => choose(value),
      `대화와 위키의 본문 폭입니다. 화면에 맞춤은 창 너비를 모두 씁니다. 단축키 ${SHORTCUT}`),
    h("div", { class: "set-row set-advanced" }, measureSwitch,  // the switch-row layout of 코드 문법 색
      h("p", { class: "help", id: "measure-help" },
        "화면에 맞춤과 넓게에서 문단 한 줄을 100자 안팎으로 끊습니다. 표, 코드, 그림은 계속 넓게 보입니다.")),
  ];
}

// For the screen's radio sync (settings.js syncChoices).
export const choices = () => ({ width: current() });

// `code`, not `key`: the shortcut also works while a Korean keyboard is on.
export function onKey(e) {
  if (e.code !== "Period" || !(e.ctrlKey || e.metaKey) || !e.shiftKey || e.altKey || e.isComposing) return false;
  if (document.getElementById("dlg")?.open) return false;
  e.preventDefault();
  cycle(true);
  return true;
}

export function init(appRef) {
  app = appRef;
  apply();
  document.addEventListener("keydown", onKey);
  addEventListener("storage", (e) => { if (e.key === null || e.key === "askdb.ui") apply(); });
}
