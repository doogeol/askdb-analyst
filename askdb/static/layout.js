// 본문 너비, before the first paint (a classic script in <head>, not a module): the stored UI prefs are read, never written,
// and the root gets data-width (fit | wide | normal | narrow), data-measure (on | off) and data-wkinfo for layout.css.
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
  const root = document.documentElement;
  root.setAttribute("data-width", WIDTHS.includes(prefs.width) ? prefs.width : "fit");
  root.setAttribute("data-measure", prefs.measure === true ? "on" : "off");
  if (prefs.wkInfo === false) root.setAttribute("data-wkinfo", "off");
})();
