// The one chart implementation, shared by the saved report and the web app.
// Design 0.9 §2.3, §5.4: a marker shape per series (● ■ ▲ ◆ ▼ ○ □ △), a direct label at the end of each
// line while there are at most four, a legend above the plot otherwise, grid and axis from tokens, and a
// role=img label that says what the plot holds. Only the custom properties --s1…--s8, --grid, --axis, --ink,
// --ink2 and --bg are read, which the report page defines as well.
function drawChart(root, tip, spec) {
  if (!spec) return;
  const NS = "http://www.w3.org/2000/svg";
  const W = Math.max(320, Math.round(root.clientWidth || 880));
  const H = W < 520 ? Math.round(W / 1.4) : Math.min(340, Math.round(W / 2.3));
  const L = 56, T = 20, B = 36;
  const make = (tag, attrs, parent) => { const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]); parent && parent.appendChild(e); return e; };
  const short = v => new Intl.NumberFormat("ko", { notation: Math.abs(v) >= 1e4 ? "compact" : "standard" }).format(v);
  const full = v => v.toLocaleString("ko-KR");
  const count = spec.series.length, n = spec.x.length, line = spec.type !== "bar";
  const last = s => { for (let i = s.values.length - 1; i >= 0; i--) if (s.values[i] !== null) return i; return -1; };
  // Hangul is about twice as wide as Latin in the 13 px label.
  const wide = text => [...text].reduce((sum, c) => sum + (c > "ᄀ" ? 13 : 7.4), 0);

  // Markers, by series index: filled ● ■ ▲ ◆ ▼, hollow ○ □ △. A 2 px ring in the page colour keeps them apart.
  const mark = (parent, k, cx, cy, color) => {
    const shape = k % 8, hollow = shape > 4, kind = hollow ? shape - 5 : shape;
    const paint = hollow ? { fill: "var(--bg)", stroke: color, "stroke-width": 2 }
      : { fill: color, stroke: "var(--bg)", "stroke-width": 2, "paint-order": "stroke" };
    const points = list => list.map(([dx, dy]) => `${cx + dx} ${cy + dy}`).join(" ");
    const at = [
      () => make("circle", { cx, cy, r: 3.5, ...paint }, parent),
      () => make("rect", { x: cx - 3.5, y: cy - 3.5, width: 7, height: 7, rx: 1, ...paint }, parent),
      () => make("polygon", { points: points([[0, -4.5], [4.2, 3], [-4.2, 3]]), "stroke-linejoin": "round", ...paint }, parent),
      () => make("polygon", { points: points([[0, -4.8], [4.8, 0], [0, 4.8], [-4.8, 0]]), "stroke-linejoin": "round", ...paint }, parent),
      () => make("polygon", { points: points([[0, 4.5], [4.2, -3], [-4.2, -3]]), "stroke-linejoin": "round", ...paint }, parent),
    ];
    return at[kind]();
  };

  const title = document.createElement("figcaption"); title.className = "chart-title"; title.textContent = spec.title; root.appendChild(title);
  const direct = line && count <= 4;
  if (count > 1 && !direct) {
    const legend = document.createElement("div"); legend.className = "legend";
    spec.series.forEach((s, i) => { const item = document.createElement("span");
      const sw = make("svg", { width: 12, height: 12, viewBox: "-6 -6 12 12", "aria-hidden": "true" });
      sw.style.verticalAlign = "-2px";
      if (line) mark(sw, i, 0, 0, `var(--s${i + 1})`);
      else make("rect", { x: -5, y: -5, width: 10, height: 10, rx: 2, fill: `var(--s${i + 1})` }, sw);
      item.append(sw, s.name); legend.appendChild(item); });
    root.appendChild(legend);
  }
  // The end labels need room at the right of the plot.
  const ends = direct ? spec.series.map(s => { const at = last(s); return at < 0 ? "" : `${s.name} ${full(s.values[at])}`; }) : [];
  const R = direct ? Math.max(12, Math.min(Math.round(W * .34), Math.ceil(Math.max(0, ...ends.map(wide))) + 14)) : 12;

  const summary = [spec.title, ...spec.series.map(s => { const at = last(s), first = s.values.findIndex(v => v !== null);
    return at < 0 ? s.name : `${s.name}: ${spec.x[first]} ${full(s.values[first])}에서 ${spec.x[at]} ${full(s.values[at])}`; })]
    .filter(Boolean).join(". ");
  const svg = make("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", "aria-label": summary }, root);
  const plot = make("g", { "aria-hidden": "true" }, svg);
  const values = spec.series.flatMap(s => s.values).filter(v => v !== null);
  let lo = Math.min(0, ...values), hi = Math.max(0, ...values); if (hi === lo) hi = lo + 1;
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
  lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const y = v => T + (H - T - B) * (hi - v) / (hi - lo), band = (W - L - R) / n;
  const x = i => L + band * (i + .5);
  const zero = [];
  for (let k = 0; lo + k * step <= hi + step / 2; k++) { const v = lo + k * step;
    const rule = make("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--grid)" }, plot);
    if (Math.abs(v) < step / 2) zero.push(rule);
    make("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, plot).textContent = short(v); }
  zero.forEach(rule => { rule.setAttribute("stroke", "var(--axis)"); plot.appendChild(rule); });
  const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((W - L - R) / 64))));
  spec.x.forEach((label, i) => { if (i % every === 0)
    make("text", { x: x(i), y: H - B + 20, "text-anchor": "middle" }, plot).textContent = label.slice(0, 14); });
  const single = count === 1 && n <= 12;
  // A label only where it fits beside its neighbours.
  const value = (v, at, top) => { const text = full(v);
    if (text.length * 7.2 <= band + 4) make("text", { class: "v", x: at, y: top, "text-anchor": "middle" }, plot).textContent = text; };
  spec.series.forEach((s, k) => {
    const color = `var(--s${k + 1})`;
    if (!line) {
      const width = Math.max(1, Math.min(48, (band * .8 - 2 * (count - 1)) / count));
      s.values.forEach((v, i) => { if (v === null) return;
        const left = x(i) - (count * width + 2 * (count - 1)) / 2 + k * (width + 2);
        const base = y(0), end = y(v), h = Math.abs(base - end), r = Math.min(4, width / 2, h), d = v >= 0 ? 1 : -1;
        make("path", { fill: color, d: `M${left} ${base}V${end + d * r}Q${left} ${end} ${left + r} ${end}` +
          `H${left + width - r}Q${left + width} ${end} ${left + width} ${end + d * r}V${base}Z` }, plot);
        if (single) value(v, left + width / 2, v >= 0 ? end - 6 : end + 14); });
    } else {
      let d = "", pen = "M";
      s.values.forEach((v, i) => { if (v === null) { pen = "M"; return; } d += `${pen}${x(i)} ${y(v)}`; pen = "L"; });
      make("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, plot);
      if (n <= 60) s.values.forEach((v, i) => v !== null && mark(plot, k, x(i), y(v), color));
      if (single) s.values.forEach((v, i) => v !== null && value(v, x(i), y(v) - 10));
    }
  });
  if (direct) {
    // The name and the last value at the end of each line, pushed apart where lines end close together.
    const rows = spec.series.map((s, k) => ({ k, at: last(s) })).filter(r => r.at >= 0)
      .map(r => ({ ...r, y: y(spec.series[r.k].values[r.at]) + 4 })).sort((a, b) => a.y - b.y);
    rows.forEach((r, i) => { if (i && r.y < rows[i - 1].y + 15) r.y = rows[i - 1].y + 15; });
    rows.forEach(r => { const t = make("text", { class: "v end", x: x(r.at) + 9, y: r.y, "text-anchor": "start" }, plot);
      t.textContent = ends[r.k]; });
  }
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
