// The one chart implementation, shared by the web app (answers, dashboard cards, the slide viewer) and the
// pages of their own (the saved report, the dashboard page), which inline look.js and this file.
//
// One look (askdb/static/look.json): colours come only from the `--lk-*` custom properties, through the
// classes of chart.css (a series is the class ch-k1…ch-k8, so its colour follows the series index and is
// never cycled); the numbers (bar width, marker size, gaps, how many direct labels, the donut's slices)
// from globalThis.askdbLook.chart when look.js is there, else from the same defaults below.
// Kinds: bar (grouped), line, area (stacked when every value is >= 0), stacked (bars), scatter (x numeric),
// donut (one series). One y axis only. Thin marks, a recessive grid, text in text inks, a legend from two
// series on, direct end labels for up to four lines or areas, a tooltip on hover that the keyboard reaches
// too (the plot takes focus; arrow keys step, Escape hides), and a 표로 보기 table where the host shows none.
function drawChart(root, tip, spec, opts) {
  if (!spec || !Array.isArray(spec.series) || !Array.isArray(spec.x)) return;
  const options = opts || {};
  const C = drawChart.tokens();
  const NS = "http://www.w3.org/2000/svg";
  const make = (tag, attrs, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) if (attrs[k] !== null && attrs[k] !== undefined) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  const html = (tag, cls, text, parent) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  };
  const full = (v) => (v === null || v === undefined ? "-" : Number(v).toLocaleString("ko-KR"));
  const wide = drawChart.wide;
  const uid = `ch${++drawChart.count}`;
  if (tip && tip.chOwner === root) drawChart.hide(tip);

  // --- the data, normalised ------------------------------------------------------------------------
  let kind = C.kinds.includes(spec.kind || spec.type) ? (spec.kind || spec.type) : "bar";
  if (kind === "stacked" && spec.series.length < 2) kind = "bar";
  if (kind === "donut" && spec.series.length !== 1) kind = "bar";
  const num = (v) => (typeof v === "number" && isFinite(v) ? v : null);
  let labels = spec.x.map((v) => String(v));
  let series = spec.series.slice(0, C.seriesMax).map((s) => ({
    name: String(s.name), values: labels.map((_, i) => num((s.values || [])[i])) }));
  let other = false;
  if (kind === "donut") {
    const folded = drawChart.fold(labels, series[0].values.map((v) => Math.max(0, v || 0)), C.donutMax);
    labels = folded.labels; series = [{ name: series[0].name, values: folded.values }];
    other = folded.other || Boolean(spec.folded);
  }
  const xv = kind === "scatter" ? labels.map((v, i) => num(Array.isArray(spec.xv) ? spec.xv[i] : Number(v))) : null;
  const count = series.length, n = labels.length;
  const lineish = kind === "line" || kind === "area";
  const stackedArea = kind === "area" && count > 1 && series.every((s) => s.values.every((v) => v === null || v >= 0));
  const last = (s) => { for (let i = s.values.length - 1; i >= 0; i--) if (s.values[i] !== null) return i; return -1; };

  // --- size ------------------------------------------------------------------------------------------
  const W = Math.max(320, Math.round(root.clientWidth || 880));
  // A donut's words: beside the ring where there is room for them, else listed under it (narrow screens).
  const donutTexts = kind === "donut" ? (() => {
    const values = series[0].values, total = values.reduce((a, b) => a + b, 0);
    return labels.map((l, i) => ({ name: l.length > 14 ? `${l.slice(0, 13)}…` : l,
      rest: ` ${full(values[i])} (${total ? Math.round((1000 * values[i]) / total) / 10 : 0}%)` }));
  })() : [];
  const donutRoom = Math.max(0, ...donutTexts.map((t) => wide(t.name, 12) + wide(t.rest, 12, true))) + 28;
  const donutList = kind === "donut" && (W - 2 * donutRoom) / 2 < 72;
  const donutR = donutList ? Math.min(W / 2 - 24, 96) : 0;
  // Document charts use their aspect ratio. Cards and slides retain their compact sizing.
  const wideHeight = Math.min(options.documentFlow ? Infinity : 340, Math.round(W / C.aspect));
  const H = kind === "donut" ? (donutList ? Math.round(2 * donutR + 36 + 20 * n)
    : W < 520 ? Math.round(W / 1.15) : Math.max(260, wideHeight))
    : Math.min(options.maxHeight ?? Infinity,
        W < 520 ? Math.round(W / C.aspectNarrow) : wideHeight);
  const fresh = !root.dataset.chDrawn;
  root.dataset.chDrawn = "1";
  root.classList.add("ch-root");
  root.classList.toggle("ch-in", fresh);

  if (spec.title) html("figcaption", "chart-title", spec.title, root);

  // A legend from two series on (a donut names its slices beside them instead).
  const shapes = kind === "line" || kind === "scatter";
  if (count > 1 && kind !== "donut") {
    const legend = html("div", "legend ch-legend", null, root);
    series.forEach((s, k) => {
      const item = html("span", "ch-item", null, legend);
      const sw = make("svg", { class: `ch-sw ch-k${k + 1}`, width: 14, height: 12, viewBox: "-7 -6 14 12", "aria-hidden": "true" });
      if (kind === "line") make("line", { class: "ch-l", x1: -7, x2: 7, y1: 0, y2: 0 }, sw);
      if (shapes) drawChart.marker(make, sw, k, 0, 0, 3.4);
      else make("rect", { class: "ch-f", x: -5, y: -5, width: 10, height: 10, rx: 2 }, sw);
      item.append(sw, s.name);
    });
  }

  // --- the summary every reader gets -----------------------------------------------------------------
  const KIND_WORD = { bar: "막대 차트", line: "선 차트", area: "영역 차트", stacked: "누적 막대 차트", scatter: "산점도", donut: "도넛 차트" };
  let summary;
  if (kind === "donut") {
    const total = series[0].values.reduce((a, b) => a + b, 0);
    summary = [spec.title, `${KIND_WORD.donut}, 합계 ${full(total)}`, labels.map((l, i) =>
      `${l} ${full(series[0].values[i])}${total ? ` (${Math.round((1000 * series[0].values[i]) / total) / 10}%)` : ""}`).join(", ")];
  } else if (kind === "scatter") {
    const xs = xv.filter((v) => v !== null);
    summary = [spec.title, `${KIND_WORD.scatter}, 점 ${xs.length}개` + (xs.length ? `, ${spec.xname || "x"} ${full(Math.min(...xs))}~${full(Math.max(...xs))}` : ""),
      ...series.map((s) => s.name)];
  } else {
    summary = [spec.title, KIND_WORD[kind], ...series.map((s) => {
      const at = last(s), first = s.values.findIndex((v) => v !== null);
      return at < 0 ? s.name : `${s.name}: ${labels[first]} ${full(s.values[first])}에서 ${labels[at]} ${full(s.values[at])}`;
    })];
  }
  summary = summary.filter(Boolean).join(". ");

  const svg = make("svg", { class: "ch-svg", viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", tabindex: 0,
    "aria-label": `${summary}. 화살표 키로 값을 하나씩 들을 수 있습니다.` }, root);
  make("title", {}, svg).textContent = spec.title || KIND_WORD[kind];
  make("desc", {}, svg).textContent = summary;
  // Textures (45° and 135°, tone on tone): drawn over every filled mark, shown only in print and forced colours.
  const defs = make("defs", {}, svg);
  for (let k = 0; k < 9; k++) {
    const gap = C.texture.gap * (1 + 0.5 * Math.floor(k / 2)), angle = C.texture.angles[k % 2];
    const p = make("pattern", { id: `${uid}-t${k}`, patternUnits: "userSpaceOnUse", width: gap, height: gap,
      patternTransform: `rotate(${angle})` }, defs);
    make("line", { class: "ch-texline", x1: 0, y1: 0, x2: 0, y2: gap, "stroke-width": C.texture.width }, p);
  }
  const plot = make("g", { class: "ch-plot", "aria-hidden": "true" }, svg);
  const textured = (mark, k) => {
    const t = mark.cloneNode(false);
    t.setAttribute("class", "ch-tex");
    t.setAttribute("fill", `url(#${uid}-t${k})`);
    t.removeAttribute("fill-opacity");
    mark.after(t);
    return mark;
  };

  // positions the tooltip, the keyboard and the highlight step through: [{ x, y, head, rows, on }]
  const spots = [];
  let hit = null;  // (index) -> highlight; set per kind

  if (kind === "donut") {
    drawDonut();
  } else {
    drawAxes();
  }

  function drawDonut() {
    const values = series[0].values, total = values.reduce((a, b) => a + b, 0);
    const texts = donutTexts;
    const R = donutList ? donutR : Math.max(48, Math.min(H / 2 - 18, (W - 2 * donutRoom) / 2));
    const r0 = R * 0.6, cx = W / 2, cy = donutList ? R + 12 : H / 2;
    const center = make("text", { class: "ch-tick", x: cx, y: cy - 4, "text-anchor": "middle" }, plot);
    center.textContent = "합계";
    // the sum stays inside the hole: a smaller size where the ring is small
    const small = wide(full(total), 18, true) > 1.6 * r0 ? " ch-small" : "";
    make("text", { class: `ch-val ch-total${small}`, x: cx, y: cy + (small ? 12 : 16), "text-anchor": "middle" }, plot).textContent = full(total);
    if (!total) return;
    const point = (a, rad) => [cx + rad * Math.sin(a), cy - rad * Math.cos(a)];
    let start = 0;
    const sides = { left: [], right: [] };
    values.forEach((v, i) => {
      const k = other && i === n - 1 ? "o" : i + 1;
      const sweep = (2 * Math.PI * v) / total, end = start + sweep;
      if (v > 0) {
        let d;
        if (sweep >= 2 * Math.PI - 1e-6) {
          d = `M${cx} ${cy - R}A${R} ${R} 0 1 1 ${cx - 0.01} ${cy - R}ZM${cx} ${cy - r0}A${r0} ${r0} 0 1 0 ${cx - 0.01} ${cy - r0}Z`;
        } else {
          const big = sweep > Math.PI ? 1 : 0;
          const [x1, y1] = point(start, R), [x2, y2] = point(end, R), [x3, y3] = point(end, r0), [x4, y4] = point(start, r0);
          d = `M${x1} ${y1}A${R} ${R} 0 ${big} 1 ${x2} ${y2}L${x3} ${y3}A${r0} ${r0} 0 ${big} 0 ${x4} ${y4}Z`;
        }
        const slice = textured(make("path", { class: `ch-f ch-slice ch-k${k}`, d, "fill-rule": "evenodd" }, plot), i);
        slice.dataset.at = String(i);
        const mid = start + sweep / 2, [ax, ay] = point(mid, R + 4);
        const right = Math.sin(mid) >= 0;
        (right ? sides.right : sides.left).push({ i, ax, ay, y: point(mid, R + 16)[1] });
        const [px, py] = point(mid, (R + r0) / 2);
        spots.push({ at: i, x: px, y: py, head: labels[i], rows: [{ k, name: series[0].name, value: texts[i].rest.trim() }], mark: slice });
      }
      start = end;
    });
    if (donutList) {
      // One row per slice under the ring, in the slices' order: a swatch, the name, the value and share.
      labels.forEach((_, i) => {
        const k = other && i === n - 1 ? "o" : i + 1, top = 2 * R + 36 + 20 * i;
        make("rect", { class: `ch-f ch-k${k}`, x: 16, y: top - 9, width: 10, height: 10, rx: 2 }, plot);
        const t = make("text", { class: "ch-label", x: 32, y: top, "text-anchor": "start" }, plot);
        make("tspan", {}, t).textContent = texts[i].name;
        make("tspan", { class: "ch-val" }, t).textContent = texts[i].rest;
      });
    }
    // Labels outside, each side pushed apart so that none covers another.
    for (const [side, list] of Object.entries(donutList ? {} : sides)) {
      list.sort((a, b) => a.y - b.y);
      list.forEach((p, j) => { if (j && p.y < list[j - 1].y + 15) p.y = list[j - 1].y + 15; });
      const over = list.length ? list[list.length - 1].y - (H - 6) : 0;
      if (over > 0) list.forEach((p) => { p.y -= over; });
      list.forEach((p) => {
        const right = side === "right", ex = cx + (right ? 1 : -1) * (R + 14);
        make("path", { class: "ch-leader", d: `M${p.ax} ${p.ay}L${ex} ${p.y}H${ex + (right ? 6 : -6)}` }, plot);
        const t = make("text", { class: "ch-label", x: ex + (right ? 9 : -9), y: p.y + 4, "text-anchor": right ? "start" : "end" }, plot);
        make("tspan", {}, t).textContent = texts[p.i].name;
        make("tspan", { class: "ch-val" }, t).textContent = texts[p.i].rest;
      });
    }
    spots.sort((a, b) => a.at - b.at);
    hit = (j) => spots.forEach((s, m) => s.mark.classList.toggle("on", m === j));
    spots.forEach((s, j) => {
      s.mark.addEventListener("pointermove", (e) => show(j, e));
      s.mark.addEventListener("pointerdown", (e) => show(j, e));
    });
  }

  function drawAxes() {
    // The y domain: the values themselves, or the sums of a stack.
    const stacks = kind === "stacked" || stackedArea ? drawChart.stacks(series.map((s) => s.values), n) : null;
    const yvals = stacks ? [...stacks.top, ...stacks.bottom] : series.flatMap((s) => s.values).filter((v) => v !== null);
    const yt = drawChart.ticks(yvals, kind !== "scatter");
    const compact = Math.max(Math.abs(yt.lo), Math.abs(yt.hi)) >= 1e4;
    const fmt = new Intl.NumberFormat("ko", { notation: compact ? "compact" : "standard", maximumFractionDigits: 2 });
    const tickTexts = [];
    for (let v = yt.lo; tickTexts.length < 16 && v <= yt.hi + yt.step / 2; v += yt.step) {
      tickTexts.push([v, fmt.format(Math.abs(v) < yt.step / 1e6 ? 0 : v)]);
    }
    const L = Math.max(36, Math.ceil(Math.max(...tickTexts.map(([, t]) => wide(t, 12)))) + 14);
    const scatterOne = kind === "scatter" && count === 1;
    const T = scatterOne ? 28 : 16;
    const B = kind === "scatter" ? 50 : 34;
    // End labels (name and last value) need room at the right.
    const direct = lineish && count <= C.directMax;
    const ends = direct ? series.map((s) => { const at = last(s); return at < 0 ? "" : `${s.name} ${full(s.values[at])}`; }) : [];
    const R = direct ? Math.max(12, Math.min(Math.round(W * 0.34), Math.ceil(Math.max(0, ...ends.map((t) => wide(t, 12, true)))) + 16)) : 14;
    const y = (v) => T + ((H - T - B) * (yt.hi - v)) / (yt.hi - yt.lo);
    const grid = make("g", { class: "ch-gridlines" }, plot);
    tickTexts.forEach(([v, text]) => {
      if (Math.abs(v) >= yt.step / 2 || kind === "scatter") make("line", { class: "ch-grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }, grid);
      make("text", { class: "ch-tick", x: L - 8, y: y(v) + 4, "text-anchor": "end" }, plot).textContent = text;
    });
    if (scatterOne) make("text", { class: "ch-name", x: L - 8, y: 14, "text-anchor": "start" }, plot).textContent = series[0].name;

    if (kind === "scatter") {
      drawScatter(L, T, B, R, y);
    } else {
      drawCategories(L, T, B, R, y, yt, stacks, direct, ends);
    }
    // The baseline over the grid, under nothing that grows from it.
    const zeroValue = kind === "scatter" ? yt.lo : 0;
    const base = make("line", { class: "ch-axis", x1: L, x2: W - R, y1: y(zeroValue), y2: y(zeroValue) });
    plot.insertBefore(base, grid.nextSibling);
  }

  function drawScatter(L, T, B, R, y) {
    const xs = xv.filter((v) => v !== null);
    const xt = drawChart.ticks(xs, false);
    const xcompact = Math.max(Math.abs(xt.lo), Math.abs(xt.hi)) >= 1e6;
    const xfmt = new Intl.NumberFormat("ko", { notation: xcompact ? "compact" : "standard", maximumFractionDigits: 2 });
    const x = (v) => L + ((W - L - R) * (v - xt.lo)) / (xt.hi - xt.lo);
    const every = Math.max(1, Math.ceil(((xt.hi - xt.lo) / xt.step + 1) / Math.max(2, Math.floor((W - L - R) / 72))));
    let j = 0;
    for (let v = xt.lo; j < 16 && v <= xt.hi + xt.step / 2; v += xt.step, j++) {
      if (j % every) continue;
      make("text", { class: "ch-tick", x: x(v), y: H - B + 20, "text-anchor": "middle" }, plot).textContent = xfmt.format(Math.abs(v) < xt.step / 1e6 ? 0 : v);
    }
    if (spec.xname) make("text", { class: "ch-name", x: W - R, y: H - 8, "text-anchor": "end" }, plot).textContent = spec.xname;
    const ring = make("circle", { class: "ch-focus", r: C.marker / 2 + 4, cx: 0, cy: 0, visibility: "hidden" }, plot);
    const marks = make("g", { class: "ch-marks" }, plot);
    const hits = make("g", { class: "ch-hits" }, plot);
    const points = [];
    series.forEach((s, k) => s.values.forEach((v, i) => {
      if (v === null || xv[i] === null) return;
      points.push({ k, i, px: x(xv[i]), py: y(v), xv: xv[i], v });
    }));
    points.sort((a, b) => a.xv - b.xv || a.v - b.v);
    points.forEach((p, m) => {
      const g = make("g", { class: `ch-k${p.k + 1}` }, marks);
      drawChart.marker(make, g, p.k, p.px, p.py, C.marker / 2);
      const h = make("circle", { class: "ch-hit", cx: p.px, cy: p.py, r: 12 }, hits);
      h.addEventListener("pointermove", (e) => show(m, e));
      h.addEventListener("pointerdown", (e) => show(m, e));
      spots.push({ x: p.px, y: p.py, head: `${spec.xname || "x"} ${full(p.xv)}`,
        rows: [{ k: p.k + 1, name: series[p.k].name, value: full(p.v) }] });
    });
    hit = (m) => {
      const p = points[m];
      // hidden by attribute: a place off the plot would still show, the drawing does not clip
      if (p) { ring.setAttribute("cx", p.px); ring.setAttribute("cy", p.py); }
      ring.setAttribute("visibility", p ? "visible" : "hidden");
    };
  }

  function drawCategories(L, T, B, R, y, yt, stacks, direct, ends) {
    const band = (W - L - R) / Math.max(1, n);
    const x = (i) => L + band * (i + 0.5);
    // Category labels: thinned to fit, cut at the token length, whole in the tooltip and the table.
    const most = 14;
    const cut = labels.map((l) => (l.length > most ? `${l.slice(0, most - 1)}…` : l));
    const widest = Math.max(24, ...cut.map((l) => wide(l, 12)));
    const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((W - L - R) / (widest + 10)))));
    cut.forEach((label, i) => { if (i % every === 0)
      make("text", { class: "ch-tick", x: x(i), y: H - B + 20, "text-anchor": "middle" }, plot).textContent = label; });
    const highlight = make(lineish ? "line" : "rect", lineish
      ? { class: "ch-cross", x1: 0, x2: 0, y1: T, y2: H - B, visibility: "hidden" }
      : { class: "ch-band", x: L, visibility: "hidden", y: T, width: band, height: H - T - B, rx: 4 }, plot);
    const marks = make("g", { class: "ch-marks" }, plot);
    const r4 = 4, gap = C.gap;
    const barPath = (left, width, from, to, round) => {
      // from: the baseline side, to: the data end; only the data end is rounded.
      const h = Math.abs(from - to), r = round ? Math.min(r4, width / 2, h) : 0, d = to <= from ? 1 : -1;
      return `M${left} ${from}V${to + d * r}Q${left} ${to} ${left + r} ${to}H${left + width - r}Q${left + width} ${to} ${left + width} ${to + d * r}V${from}Z`;
    };

    if (kind === "bar") {
      const width = Math.max(1, Math.min(C.barMax, (band * 0.8 - gap * (count - 1)) / count));
      const single = count === 1 && n <= 12;
      series.forEach((s, k) => s.values.forEach((v, i) => {
        if (v === null) return;
        const left = x(i) - (count * width + gap * (count - 1)) / 2 + k * (width + gap);
        const base = y(0), end = y(v);
        textured(make("path", { class: `ch-f ch-k${k + 1}`, d: barPath(left, width, base, end, true) }, marks), k);
        if (single) {
          const text = full(v);
          if (wide(text, 12, true) <= band + 4) make("text", { class: "ch-val", x: left + width / 2, y: v >= 0 ? end - 6 : end + 15, "text-anchor": "middle" }, plot).textContent = text;
        }
      }));
    } else if (kind === "stacked") {
      const width = Math.max(1, Math.min(C.barMax, band * 0.6));
      for (let i = 0; i < n; i++) {
        let up = 0, down = 0;
        const left = x(i) - width / 2;
        const lastUp = series.map((s) => s.values[i]).reduce((m, v, k) => (v > 0 ? k : m), -1);
        const lastDown = series.map((s) => s.values[i]).reduce((m, v, k) => (v < 0 ? k : m), -1);
        series.forEach((s, k) => {
          const v = s.values[i];
          if (!v) return;
          const from = v > 0 ? up : down, to = from + v;
          if (v > 0) up = to; else down = to;
          let a = y(from);
          const b = y(to);
          if (from !== 0) a += v > 0 ? -gap : gap;  // the 2 px surface gap between segments
          if ((v > 0 && a <= b) || (v < 0 && a >= b)) return;
          textured(make("path", { class: `ch-f ch-k${k + 1}`, d: barPath(left, width, a, b, k === (v > 0 ? lastUp : lastDown)) }, marks), k);
        });
      }
    } else {
      // line and area
      const lower = (k, i) => (stackedArea ? stacks.cum[k][i] - (series[k].values[i] || 0) : 0);
      const upper = (k, i) => (stackedArea ? stacks.cum[k][i] : series[k].values[i]);
      series.forEach((s, k) => {
        const g = make("g", { class: `ch-k${k + 1}` }, marks);
        const runs = [];
        let run = [];
        s.values.forEach((v, i) => {
          if (v === null && !stackedArea) { if (run.length) runs.push(run); run = []; return; }
          run.push(i);
        });
        if (run.length) runs.push(run);
        runs.forEach((idx) => {
          const top = idx.map((i, m) => `${m ? "L" : "M"}${x(i)} ${y(upper(k, i))}`).join("");
          if (kind === "area") {
            const bottom = idx.slice().reverse().map((i) => `L${x(i)} ${y(lower(k, i))}`).join("");
            textured(make("path", { class: "ch-f ch-area", d: `${top}${bottom}Z`, "fill-opacity": C.areaOpacity }, g), k);
          }
          make("path", { class: `ch-l ch-line ch-d${k + 1}`, d: top, "stroke-width": C.line }, g);
        });
        if (kind === "line" && n <= 60) s.values.forEach((v, i) => v !== null && drawChart.marker(make, g, k, x(i), y(v), C.marker / 2));
        const at = last(s);
        if (kind === "area" && at >= 0) drawChart.marker(make, g, 0, x(at), y(upper(k, at)), C.marker / 2);
      });
      if (direct) {
        // Name and last value beside the end of each line; ends close together are pushed apart.
        const rows = series.map((s, k) => ({ k, at: last(s) })).filter((r) => r.at >= 0)
          .map((r) => ({ ...r, y: y(stackedArea ? stacks.cum[r.k][r.at] - (series[r.k].values[r.at] || 0) / 2 : upper(r.k, r.at)) + 4 }))
          .sort((a, b) => a.y - b.y);
        rows.forEach((r, i) => { if (i && r.y < rows[i - 1].y + 15) r.y = rows[i - 1].y + 15; });
        rows.forEach((r) => {
          make("text", { class: "ch-end", x: x(r.at) + 10, y: r.y, "text-anchor": "start" }, plot).textContent = ends[r.k];
        });
      }
    }
    const hits = make("g", { class: "ch-hits" }, plot);
    labels.forEach((label, i) => {
      const h = make("rect", { class: "ch-hit", x: L + band * i, y: T, width: band, height: H - T - B }, hits);
      h.addEventListener("pointermove", (e) => show(i, e));
      h.addEventListener("pointerdown", (e) => show(i, e));
      const rows = series.map((s, k) => ({ k: k + 1, name: s.name, value: full(s.values[i]) }));
      if (kind === "stacked" || stackedArea) rows.reverse();  // the order of the stack, top first
      spots.push({ x: x(i), y: T, head: label, rows });
    });
    hit = (i) => {
      const on = i !== null && i >= 0;
      if (on && lineish) { highlight.setAttribute("x1", x(i)); highlight.setAttribute("x2", x(i)); }
      else if (on) highlight.setAttribute("x", L + band * i);
      highlight.setAttribute("visibility", on ? "visible" : "hidden");
    };
  }

  // --- the tooltip, by pointer and by keyboard -------------------------------------------------------
  const live = html("p", "ch-live", null, root);
  live.setAttribute("role", "status");
  live.setAttribute("aria-live", "polite");
  let current = -1;
  function show(j, event) {
    if (!spots[j]) return;
    current = j;
    hit(j);
    const s = spots[j];
    if (tip) {
      tip.replaceChildren();
      tip.chOwner = root;
      html("div", "ch-tip-head", s.head, tip);
      s.rows.forEach((r) => {
        const row = html("div", "ch-tip-row", null, tip);
        html("span", `ch-key ch-k${r.k}${lineish || kind === "scatter" ? " ch-key-line" : ""}`, null, row);
        html("strong", null, r.value, row);
        html("span", null, ` ${r.name}`, row);
      });
      tip.classList.add("ch-tip");
      drawChart.guard(tip);
      const box = svg.getBoundingClientRect(), scale = box.width / W || 1;
      const ax = event && event.clientX !== undefined ? event.clientX : box.left + s.x * scale;
      const ay = event && event.clientY !== undefined ? event.clientY : box.top + s.y * scale;
      const vw = document.documentElement.clientWidth || innerWidth, vh = document.documentElement.clientHeight || innerHeight;
      const left = Math.max(8, Math.min(ax + 14, vw - tip.offsetWidth - 8));
      const top = ay + 14 + tip.offsetHeight > vh - 8 ? Math.max(8, ay - tip.offsetHeight - 10) : ay + 14;
      tip.style.setProperty("--ch-x", `${Math.round(left)}px`);
      tip.style.setProperty("--ch-y", `${Math.round(top)}px`);
    }
    if (!event || event.type === "keydown") {
      live.textContent = `${s.head}: ${s.rows.map((r) => `${r.name} ${r.value}`).join(", ")}`;
    }
  }
  function hide() {
    current = -1;
    if (hit) hit(null);
    if (tip && tip.chOwner === root) drawChart.hide(tip);
  }
  svg.addEventListener("pointerleave", hide);
  svg.addEventListener("blur", hide);
  svg.addEventListener("focus", () => { if (svg.matches(":focus-visible") && spots.length) show(Math.max(0, current), { type: "keydown" }); });
  svg.addEventListener("keydown", (e) => {
    if (!spots.length) return;
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    let to = null;
    if (step) to = Math.max(0, Math.min(spots.length - 1, (current < 0 ? (step > 0 ? -1 : spots.length) : current) + step));
    else if (e.key === "Home") to = 0;
    else if (e.key === "End") to = spots.length - 1;
    else if (e.key === "Escape") { if (current >= 0) { e.preventDefault(); e.stopPropagation(); hide(); } return; }
    if (to === null) return;
    e.preventDefault();
    show(to, { type: "keydown" });
  });

  // --- the same numbers as a table -------------------------------------------------------------------
  if (options.table !== false) {
    const id = `${uid}-table`;
    const toggle = html("button", "ch-tablebtn", "표로 보기", root);
    toggle.type = "button";
    toggle.setAttribute("aria-controls", id);
    const wrap = html("div", "ch-tablewrap", null, root);
    wrap.id = id;
    const table = html("table", "ch-table", null, wrap);
    html("caption", "ch-live", `${spec.title || KIND_WORD[kind]} 자료`, table);
    const headRow = html("tr", null, null, html("thead", null, null, table));
    const heads = kind === "donut" ? [spec.xname || "항목", series[0].name, "비율"] : [spec.xname || "항목", ...series.map((s) => s.name)];
    heads.forEach((t, c) => { const th = html("th", c ? "n" : null, t, headRow); th.scope = "col"; });
    const body = html("tbody", null, null, table);
    const total = kind === "donut" ? series[0].values.reduce((a, b) => a + b, 0) : 0;
    labels.forEach((l, i) => {
      const tr = html("tr", null, null, body);
      const th = html("th", null, kind === "scatter" ? full(xv[i]) : l, tr);
      th.scope = "row";
      if (kind === "donut") {
        html("td", "n", full(series[0].values[i]), tr);
        html("td", "n", total ? `${Math.round((1000 * series[0].values[i]) / total) / 10}%` : "-", tr);
      } else series.forEach((s) => html("td", "n", full(s.values[i]), tr));
    });
    const set = (open) => {
      wrap.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.textContent = open ? "표 숨기기" : "표로 보기";
      if (open) root.dataset.chTable = "1"; else delete root.dataset.chTable;
    };
    set(root.dataset.chTable === "1");
    toggle.addEventListener("click", () => set(wrap.hidden));
  }
}

drawChart.count = 0;

// The chart numbers of look.json, or the same values when look.js is not on the page.
drawChart.tokens = function () {
  const base = { kinds: ["bar", "line", "area", "stacked", "scatter", "donut"], barMax: 48, marker: 8, gap: 2, line: 2,
    areaOpacity: 0.16, directMax: 4, seriesMax: 8, donutMax: 6, aspect: 2.3, aspectNarrow: 1.4,
    texture: { angles: [45, 135], gap: 6, width: 1.5 } };
  const look = globalThis.askdbLook && globalThis.askdbLook.chart;
  if (!look) return base;
  return Object.assign({}, base, look, { texture: Object.assign({}, base.texture, look.texture || {}) });
};

// A conservative width in px: Hangul, Han and kana one em, the rest 0.6 em (0.64 bold), as look.py's.
drawChart.wide = function (text, size, bold) {
  let em = 0;
  for (const c of String(text)) em += /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]/.test(c) ? 1 : bold ? 0.64 : 0.6;
  return em * size;
};

// Clean ticks for a set of values: about four steps of 1, 2, 2.5 or 5 times a power of ten; with zero
// inside when `zero` (bars grow from it), else just around the values (scatter).
drawChart.ticks = function (values, zero) {
  const finite = values.filter((v) => typeof v === "number" && isFinite(v));
  let lo = finite.length ? Math.min(...finite) : 0, hi = finite.length ? Math.max(...finite) : 1;
  if (zero) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
  // Adjacent floating-point readings can make a quarter of their range too small to advance a tick.
  if (hi - lo <= 8 * Number.EPSILON * Math.max(Math.abs(lo), Math.abs(hi))) {
    if (zero || lo === 0) hi = lo + 1;
    else { const pad = Math.abs(lo) / 10 || 1; lo -= pad; hi += pad; }
  }
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  return { lo: Math.floor(lo / step + 1e-9) * step, hi: Math.ceil(hi / step - 1e-9) * step, step };
};

// A donut keeps at most `most` slices: the most - 1 largest in their order, the rest summed as 기타.
drawChart.fold = function (labels, values, most) {
  if (labels.length <= most) return { labels: labels.slice(), values: values.slice(), other: false };
  const keep = new Set(values.map((v, i) => [v, i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, most - 1).map(([, i]) => i));
  const out = { labels: [], values: [], other: true };
  let rest = 0;
  values.forEach((v, i) => { if (keep.has(i)) { out.labels.push(labels[i]); out.values.push(v); } else rest += v; });
  out.labels.push("기타");
  out.values.push(rest);
  return out;
};

// Running sums of a stack: cum[k][i] is the top (or, below zero, the bottom) of series k at i; top and
// bottom are the extremes of every position. Empty values count as zero.
drawChart.stacks = function (lists, n) {
  const up = new Array(n).fill(0), down = new Array(n).fill(0), cum = [];
  lists.forEach((values) => {
    cum.push(values.map((v, i) => {
      const x = v || 0;
      if (x >= 0) { up[i] += x; return up[i]; }
      down[i] += x;
      return down[i];
    }));
  });
  return { cum, top: up, bottom: down };
};

// A marker by series index: filled ● ■ ▲ ◆ ▼, hollow ○ □ △, with a 2 px ring in the surface colour.
drawChart.marker = function (make, parent, k, cx, cy, r) {
  const shape = k % 8, hollow = shape > 4, kind = hollow ? shape - 5 : shape;
  const cls = hollow ? "ch-p ch-hollow" : "ch-p";
  const s = r / 4;
  const points = (list) => list.map(([dx, dy]) => `${cx + dx * s} ${cy + dy * s}`).join(" ");
  if (kind === 0) return make("circle", { class: cls, cx, cy, r }, parent);
  if (kind === 1) return make("rect", { class: cls, x: cx - r * 0.9, y: cy - r * 0.9, width: r * 1.8, height: r * 1.8, rx: 1 }, parent);
  if (kind === 2) return make("polygon", { class: cls, points: points([[0, -5.2], [4.8, 3.4], [-4.8, 3.4]]) }, parent);
  if (kind === 3) return make("polygon", { class: cls, points: points([[0, -5.4], [5.4, 0], [0, 5.4], [-5.4, 0]]) }, parent);
  return make("polygon", { class: cls, points: points([[0, 5.2], [4.8, -3.4], [-4.8, -3.4]]) }, parent);
};

// A readout whose chart was taken away (the view redrawn, the slide changed) goes at the next pointer move.
drawChart.guard = function (tip) {
  drawChart.shown = tip;
  if (drawChart.guarded) return;
  drawChart.guarded = true;
  document.addEventListener("pointerover", (e) => {
    const t = drawChart.shown;
    if (t && t.chOwner && (!t.chOwner.isConnected || !(e.target.closest && e.target.closest(".ch-svg")))) drawChart.hide(t);
  }, true);
};

drawChart.hide = function (tip) {
  tip.classList.remove("ch-tip");
  tip.chOwner = null;
};
