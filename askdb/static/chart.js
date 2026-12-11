// The one chart implementation, shared by the saved report and the web app.
function drawChart(root, tip, spec) {
  if (!spec) return;
  const NS = "http://www.w3.org/2000/svg";
  const W = Math.max(320, Math.round(root.clientWidth || 880)), H = W < 520 ? 240 : 320, L = 56, R = 12, T = 20, B = 36;
  const make = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]); parent && parent.appendChild(e); return e; };
  const title = document.createElement("figcaption"); title.className = "chart-title"; title.textContent = spec.title; root.appendChild(title);
  if (spec.series.length > 1) {
    const legend = document.createElement("div"); legend.className = "legend";
    spec.series.forEach((s, i) => { const item = document.createElement("span"), sw = document.createElement("i");
      sw.style.background = `var(--s${i + 1})`; item.append(sw, s.name); legend.appendChild(item); });
    root.appendChild(legend);
  }
  const svg = make("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img",
    "aria-label": [spec.title, ...spec.series.map(s => s.name)].join(", ") }, root);
  const plot = make("g", { "aria-hidden": "true" }, svg);
  const values = spec.series.flatMap(s => s.values).filter(v => v !== null);
  let lo = Math.min(0, ...values), hi = Math.max(0, ...values); if (hi === lo) hi = lo + 1;
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const y = v => T + (H - T - B) * (hi - v) / (hi - lo), n = spec.x.length, band = (W - L - R) / n;
  const x = i => L + band * (i + .5);
  const short = v => new Intl.NumberFormat("ko", { notation: Math.abs(v) >= 1e4 ? "compact" : "standard" }).format(v);
  const full = v => v.toLocaleString("ko-KR");
  const zero = [];
  for (let k = 0; lo + k * step <= hi + step / 2; k++) { const v = lo + k * step;
    const line = make("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--grid)" }, plot);
    if (Math.abs(v) < step / 2) zero.push(line);
    make("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, plot).textContent = short(v); }
  zero.forEach(line => { line.setAttribute("stroke", "var(--axis)"); plot.appendChild(line); });
  const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((W - L - R) / 64))));
  spec.x.forEach((label, i) => { if (i % every === 0)
    make("text", { x: x(i), y: H - B + 20, "text-anchor": "middle" }, plot).textContent = label.slice(0, 14); });
  const count = spec.series.length, direct = count === 1 && n <= 12;
  // A label only where it fits beside its neighbours.
  const value = (v, at, top) => { const text = full(v);
    if (text.length * 7.2 <= band + 4) make("text", { class: "v", x: at, y: top, "text-anchor": "middle" }, plot).textContent = text; };
  spec.series.forEach((s, k) => {
    const color = `var(--s${k + 1})`;
    if (spec.type === "bar") {
      const width = Math.max(1, Math.min(48, (band * .8 - 2 * (count - 1)) / count));
      s.values.forEach((v, i) => { if (v === null) return;
        const left = x(i) - (count * width + 2 * (count - 1)) / 2 + k * (width + 2);
        const base = y(0), end = y(v), h = Math.abs(base - end), r = Math.min(4, width / 2, h), d = v >= 0 ? 1 : -1;
        make("path", { fill: color, d: `M${left} ${base}V${end + d * r}Q${left} ${end} ${left + r} ${end}` +
          `H${left + width - r}Q${left + width} ${end} ${left + width} ${end + d * r}V${base}Z` }, plot);
        if (direct) value(v, left + width / 2, v >= 0 ? end - 6 : end + 14); });
    } else {
      let d = "", pen = "M";
      s.values.forEach((v, i) => { if (v === null) { pen = "M"; return; } d += `${pen}${x(i)} ${y(v)}`; pen = "L"; });
      make("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round" }, plot);
      if (n <= 60) s.values.forEach((v, i) => v !== null &&
        make("circle", { cx: x(i), cy: y(v), r: 4, fill: color, stroke: "var(--bg)", "stroke-width": 2 }, plot));
      if (direct) s.values.forEach((v, i) => v !== null && value(v, x(i), y(v) - 10));
    }
  });
  spec.x.forEach((label, i) => {
    const hit = make("rect", { x: L + band * i, y: T, width: band, height: H - T - B, fill: "transparent" }, plot);
    const show = e => { tip.style.display = "block";
      tip.textContent = [label, ...spec.series.map(s => `${s.name}: ${s.values[i] === null ? "-" : full(s.values[i])}`)].join("\n");
      tip.style.left = Math.max(8, Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8)) + "px";
      tip.style.top = Math.min(e.clientY + 12, innerHeight - tip.offsetHeight - 8) + "px"; };
    hit.addEventListener("mousemove", show);
    hit.addEventListener("pointerdown", show);
    hit.addEventListener("pointerleave", () => tip.style.display = "none");
  });
}
