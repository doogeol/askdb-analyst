// An address people copy or scan: the full http://… in plain selectable text, a 복사 button and a QR toggle.
// The server makes the matrix (askdb/qr.py, POST /api/share/qr); this draws it as one <svg> with one <path>.
import { h, fill, btn, copyButton } from "./ui.js";

const SVG = "http://www.w3.org/2000/svg";
const QUIET = 4;  // modules of white around the code: scanners need it

// `rows`: strings of 0 and 1, one per row of modules. Colours come from CSS (.qr-svg, .qr-dark), never from here.
export function qrSvg(rows, url = "") {
  const size = rows.length, side = size + QUIET * 2;
  let d = "";
  rows.forEach((row, y) => {
    for (let x = 0; x < size;) {
      if (row[x] !== "1") { x += 1; continue; }
      let end = x;
      while (end < size && row[end] === "1") end += 1;
      d += `M${x + QUIET} ${y + QUIET}h${end - x}v1h${x - end}z`;  // a run of dark modules is one rectangle
      x = end;
    }
  });
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", `0 0 ${side} ${side}`);
  svg.setAttribute("class", "qr-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `QR 코드: ${url}`);
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("class", "qr-dark");
  path.setAttribute("d", d);
  svg.append(path);
  return svg;
}

// One address as the screens show it. `key` names its parts for tests (`<key>-url`, `<key>-copy`, `<key>-qr`).
export function addressLine(app, url, key = "wk-addr") {
  const text = h("code", { class: "wk-share-url", "data-key": `${key}-url` }, url);
  const holder = h("div", { class: "qr-box", hidden: true, "aria-live": "polite" });
  let drawn = false;
  const toggle = btn("QR", async () => {
    holder.hidden = !holder.hidden;
    toggle.setAttribute("aria-pressed", String(!holder.hidden));
    if (holder.hidden || drawn) return;
    try {
      const got = await app.api("/api/share/qr", "POST", { text: url });
      fill(holder, qrSvg(got.rows, url), h("p", { class: "help" }, "휴대폰 카메라로 비추면 이 주소가 열립니다. 같은 네트워크에 있어야 합니다."));
      drawn = true;
    } catch (error) {
      fill(holder, h("p", { class: "error", role: "alert" }, error.message || String(error)));
    }
  }, { kind: "small", attrs: { "data-key": `${key}-qr`, "aria-pressed": "false", "aria-label": "QR 코드 보기" } });
  return h("div", { class: "stack wk-addr" }, h("div", { class: "row" }, text, copyButton(url, text, `${key}-copy`), toggle), holder);
}
