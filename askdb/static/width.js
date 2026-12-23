// 본문 너비 (설정 › 화면, the 너비 button of the 대화 and 위키 heads, Ctrl+Shift+.): how wide the chat and wiki text runs.
// The choice is a UI pref (app.pref / app.setPref, like 밀도); the root attributes are what layout.css reads. layout.js sets
// them before the first paint, this module keeps them in step afterwards (also when another window changes them).
import { h, icon, toast, openDialog, btn } from "./ui.js";

export const WIDTHS = ["fit", "wide", "normal", "narrow"];  // the order the button walks through
export const WIDTH_WORDS = { fit: "화면에 맞춤", wide: "넓게", normal: "보통", narrow: "좁게", custom: "직접 설정" };
export const SHORTCUT = "Ctrl+Shift+.";

let app = null;
let measureSwitch = null;
const root = document.documentElement;

const MIN_PX = 320, MAX_PX = 3840, DEFAULT_PX = 1100;
export const displayPixels = (value) => Number.isInteger(value) && value >= MIN_PX && value <= MAX_PX ? value : DEFAULT_PX;
const localKey = (view = app?.state?.view) => view === "ask" ? "widthChat" : view === "wiki" ? "widthWiki" : "";
const local = (key = localKey()) => {
  const choice = key && app?.pref(key);
  return choice && (choice.width === "custom" || WIDTHS.includes(choice.width)) ? choice : null;
};
const pixels = () => displayPixels(local()?.widthPx ?? app?.pref("widthPx"));
export const widthOf = (value) => (value === "custom" || WIDTHS.includes(value) ? value : "fit");
export const nextWidth = (value) => WIDTHS[(WIDTHS.indexOf(widthOf(value)) + 1) % WIDTHS.length];
const current = () => widthOf(local()?.width ?? app?.pref("width"));
const measureOn = () => app?.pref("measure") === true;
const infoShown = () => app?.pref("wkInfo") !== false;

// The words of the head button: what it is now and what a press makes it.
const currentWord = (value) => value === "custom" ? pixels() + "px" : WIDTH_WORDS[widthOf(value)];
export const widthLabel = (value) => `본문 너비: ${currentWord(value)}. 누르면 ${WIDTH_WORDS[nextWidth(value)]} (${SHORTCUT})`;

function showWidth(value, px) {
  if (value === "custom") root.style.setProperty("--wl-custom", px + "px");
  root.setAttribute("data-width", value);
}

export function apply() {
  const value = current();
  showWidth(value, pixels());
  root.setAttribute("data-measure", measureOn() ? "on" : "off");
  if (infoShown()) root.removeAttribute("data-wkinfo");
  else root.setAttribute("data-wkinfo", "off");
  for (const button of document.querySelectorAll("[data-key=width-cycle]")) {
    button.setAttribute("aria-label", widthLabel(value));
    button.setAttribute("data-tip", widthLabel(value));
  }
  for (const button of document.querySelectorAll("[data-key=width-custom]")) {
    button.classList.toggle("wl-active", value === "custom");
    button.setAttribute("data-tip", "본문 너비 직접 설정 · " + currentWord(value));
  }
  for (const status of document.querySelectorAll(".wl-choice")) {
    const words = ["공통 " + currentWord(widthOf(app.pref("width")))];
    for (const [view, label] of [["ask", "대화"], ["wiki", "위키"]]) {
      const item = local(localKey(view));
      if (item) words.push(label + " " + (item.width === "custom" ? displayPixels(item.widthPx) + "px" : WIDTH_WORDS[item.width]));
    }
    status.textContent = words.join(" · ");
  }
  for (const button of document.querySelectorAll("[data-key=wk-info-toggle]")) {
    button.setAttribute("aria-pressed", String(infoShown()));
  }
  for (const radio of document.querySelectorAll("input[name=width]")) radio.checked = radio.value === value;
  if (measureSwitch && measureSwitch.checked !== measureOn()) measureSwitch.setChecked(measureOn());
}

export function choose(value, say = false, only = !!local(), px = pixels()) {
  const next = widthOf(value);
  if (only && localKey()) {
    app.setPref(localKey(), { width: next, widthPx: px });
  } else {
    // A shared choice replaces any separate chat and wiki widths.
    for (const key of ["widthChat", "widthWiki"]) if (local(key)) app.setPref(key, null);
    if (next === "custom") app.setPref("widthPx", px);
    app.setPref("width", next);
  }
  apply();
  if (say) toast(`본문 너비: ${WIDTH_WORDS[next]}`);
}

export const cycle = (say = true) => choose(nextWidth(current()), say);

// Preview changes only this window. Saving is explicit and closing with Escape
// returns to the saved width, including changes made meanwhile in another window.
function customise() {
  const options = { min: MIN_PX, max: MAX_PX, step: 1, value: pixels(), "aria-describedby": "wl-hint" };
  const field = h("input", { ...options, type: "number", inputmode: "numeric", class: "input", required: true,
    "aria-label": "본문 너비 픽셀", "data-key": "width-pixels" });
  const slider = h("input", { ...options, type: "range", "aria-label": "본문 너비 조절", "data-key": "width-range" });
  const only = localKey() && h("input", { type: "checkbox", "data-key": "width-only", checked: !!local() });
  const scope = only && h("label", { class: "wl-only" }, only, app.state.view === "wiki" ? "위키에만 적용" : "대화에만 적용");
  const status = h("p", { class: "help", id: "wl-hint", role: "status" });
  const submit = btn("적용", null, { kind: "primary", attrs: { type: "submit", "data-key": "width-apply" } });
  function preview() {
    const valid = field.validity.valid;
    submit.disabled = !valid;
    field.setAttribute("aria-invalid", String(!valid));
    if (!valid) {
      status.textContent = `${MIN_PX}~${MAX_PX}px 사이의 정수를 입력해 주세요.`;
      return;
    }
    slider.value = field.value;
    showWidth("custom", field.valueAsNumber);
    status.textContent = (only?.checked ? "다른 화면의 너비는 유지됩니다." : "대화와 위키 모두에 적용됩니다.") +
      " 창이 좁으면 화면에 맞춰 줄어듭니다.";
  }
  if (only) only.addEventListener("change", preview);
  field.addEventListener("input", preview);
  slider.addEventListener("input", () => { field.value = slider.value; preview(); });
  const reset = btn("화면에 맞춤", () => {
    if (!only?.checked) app.setPref("widthPx", DEFAULT_PX);
    choose("fit", false, !!only?.checked, DEFAULT_PX);
    dialog.close();
  }, { kind: "quiet", attrs: { "data-key": "width-reset" } });
  const dialog = openDialog({ title: "본문 너비 직접 설정", cls: "width-dialog",
    body: h("div", { class: "wl-controls" }, field, h("span", null, "px"), slider, scope, status),
    footer: [reset, btn("취소", () => dialog.close()), submit],
    onSubmit: () => {
      if (!field.validity.valid) return;
      choose("custom", false, !!only?.checked, field.valueAsNumber);
      dialog.close();
    }, onClose: apply });
  preview();
}

export function button() {
  const value = current();
  return h("div", { class: "vh-width", role: "group", "aria-label": "본문 너비" },
    h("button", { type: "button", class: "btn quiet iconbtn", "data-key": "width-cycle",
      "aria-label": widthLabel(value), "data-tip": widthLabel(value), onclick: () => cycle(true) }, icon("width")),
    btn([icon("chev-down", "s14"), icon("width", "wl-mobile")], customise, { kind: "quiet wl-custom" + (value === "custom" ? " wl-active" : ""),
      attrs: { "data-key": "width-custom", "aria-label": "본문 너비 직접 설정", "aria-haspopup": "dialog",
        "data-tip": "본문 너비 직접 설정 · " + currentWord(value) } }));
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
    h("div", { class: "set-row" },
      h("div", { class: "set-label" }, h("span", { class: "label" }, "본문 너비 직접 설정"),
        h("p", { class: "help" }, h("span", { class: "wl-choice" }, "현재 " + currentWord(current())),
          " · 직접 설정한 너비는 글줄 길이 제한보다 우선합니다.")),
      btn("픽셀로 조절", customise, { kind: "small", glyph: "width",
        attrs: { "data-key": "width-configure", "aria-haspopup": "dialog" } })),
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
