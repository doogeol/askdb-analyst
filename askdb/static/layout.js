// 본문 너비, before the first paint (a classic script in <head>, not a module): the stored UI prefs are read, never written,
// and the root gets data-width (fit | wide | normal | narrow | custom), data-measure (on | off) and data-wkinfo for layout.css.
// width.js changes them later, through app.js's prefs.
(function () {
  "use strict";
  const UI_KEY = "askdb.ui";
  const WIDTHS = ["fit", "wide", "normal", "narrow"];
  let prefs = null;
  try {
    prefs = JSON.parse(localStorage.getItem(UI_KEY));
  } catch (error) {
    prefs = null;
  }
  if (!prefs || typeof prefs !== "object") prefs = {};
  const section = globalThis.location?.hash?.split("/")[2];
  const scoped = section === "ask" ? prefs.widthChat : section === "wiki" ? prefs.widthWiki : null;
  if (scoped && (scoped.width === "custom" || WIDTHS.includes(scoped.width))) {
    prefs = { ...prefs, width: scoped.width, widthPx: scoped.widthPx };
  }
  const root = document.documentElement;
  if (prefs.width === "custom") {
    const px = prefs.widthPx;
    root.style.setProperty("--wl-custom", (Number.isInteger(px) && px >= 320 && px <= 3840 ? px : 1100) + "px");
    root.setAttribute("data-width", "custom");
  } else root.setAttribute("data-width", WIDTHS.includes(prefs.width) ? prefs.width : "fit");
  root.setAttribute("data-measure", prefs.measure === true ? "on" : "off");
  if (prefs.wkInfo === false) root.setAttribute("data-wkinfo", "off");
})();
